"""The checks of the image archive of a build and its publication (ADR-865 section 4, ADR-538 section 4c point 5, spec
16 section 18.8).

**Checks before any push** (`check_archive`): the archive is read as a stream (`tarfile` mode `r|`) and never unpacked
to disk. It is a tar whose entries are only the regular files `oci-layout`, `index.json` and `blobs/sha256/<64 hex>`
and the directories `blobs` and `blobs/sha256` - no link, device or other name (`archive_entry`, also for a name
twice). Every blob has the SHA-256 of its name (`archive_blob`). `index.json` (at most `MANIFEST_MAX` bytes) names
exactly one manifest; an index of one manifest is followed once (`archive_index`); the manifest and its configuration
are at most `MANIFEST_MAX` bytes (`archive_oversized`); every blob the manifest names exists with the size it names
(`archive_blob`); the platform of the descriptors that name one and of the configuration is `linux/arm64`
(`archive_platform`). The size and SHA-256 of the whole file must be those the runner reported (`archive_mismatch`),
and a file that is no tar or cannot be read is `archive_unreadable`. Each pass reads the file once; a pass reads only
the blobs it needs into memory (at most `MANIFEST_MAX` bytes each).

**Push** (`Publisher`, OCI distribution v2): every request first goes without a credential or with the bearer token
the publisher holds for the image; a `401` with `WWW-Authenticate: Bearer realm=...,service=...` is answered at the
realm with the registry token the publisher is given (`credential`, HTTP basic), asking only for
`repository:<image>:pull,push`. The realm must be `https://<token_host>/...` of the publisher, else nothing is sent
(`realm_refused`). The bearer token is kept in memory only, for at most `TOKEN_KEEP_S` seconds, and goes only to
`https://<host>/v2/...` of the configuration: every URL is built from the configured host, except the upload's
`Location` (checked below), and no redirect is followed (`follow_redirects=False`). Then:

- `state`: `HEAD /v2/<image>/manifests/<sha>` and `.../<tag>` - `unchanged` when both name the same digest, `retag`
  when only the commit tag exists, else `build` (restart idempotence, ADR-865 section 2);
- `publish`: every blob the registry lacks (`HEAD /v2/<image>/blobs/<digest>` answers `404`) is uploaded (`POST
  /v2/<image>/blobs/uploads/`, `202` with `Location`, then one `PUT <location>?digest=<digest>` with the blob, `201`;
  the `Location`, absolute or a path, must resolve to `https` on the configured host without a port, else nothing is
  sent and the upload is `invalid`);
  the manifest is written under the commit tag (`PUT /v2/<image>/manifests/<sha>`, `201`), confirmed (`HEAD` of that
  tag names the manifest's digest, as does the `Docker-Content-Digest` of the write when it names one), and only then
  written under the channel tag;
- `retag`: the manifest of the commit tag is read (`GET`, its digest checked) and written under the channel tag.

The external image rules (ADR-538 section 4c, amendment of #1632) push by digest and tag immutably:
`publish_digest` uploads the blobs and writes the manifest under its own digest only, `put_blob` and `put_manifest`
write the signature of `agent_runner.ci.signing`, `manifest`, `blob` and `digest_of` read back what the registry holds
(every content checked against its digest), and `bind` writes a revision tag only when it names no other manifest
(`channel bound` otherwise).

Every failure is `PublishError(call, reason)` with closed codes: `call` one of `CALLS`, `reason` one of `REASONS`. The
caller counts it by `call` and ends the build `error`; the channel tag is written last, so it stays where it was.
"""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

import httpx

from agent_runner.ci.build import REVISION_LABEL, SHA
from agent_runner.httpshare import Client

MANIFEST_MAX = 4 * 1024**2
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
DOCKER_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
MANIFESTS = frozenset({OCI_MANIFEST, DOCKER_MANIFEST})
INDEXES = frozenset({OCI_INDEX, DOCKER_LIST})
ACCEPT = ", ".join(sorted(MANIFESTS | INDEXES))
BLOB = re.compile(r"blobs/sha256/([0-9a-f]{64})")
DIRECTORIES = frozenset({"blobs", "blobs/sha256"})
FILES = frozenset({"oci-layout", "index.json"})
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PLATFORM = ("linux", "arm64")
CHUNK = 1024 * 1024
TOKEN_KEEP_S = 300.0
"""A bearer token is used for at most this long (and never beyond the registry's `expires_in` minus a margin)."""
TOKEN_MARGIN_S = 10.0
TIMEOUT_S = 60.0
CALLS = frozenset({"token", "state", "blob", "upload", "manifest", "confirm", "channel"})
REASONS = frozenset(
    {
        "unreadable",
        "realm_refused",
        "unauthorized",
        "denied",
        "not_found",
        "server",
        "unreachable",
        "invalid",
        "digest",
        "bound",
    }
)
ARCHIVE_REASONS = frozenset(
    {
        "archive_unreadable",
        "archive_entry",
        "archive_blob",
        "archive_index",
        "archive_oversized",
        "archive_platform",
        "archive_mismatch",
    }
)
UNCHANGED, RETAG, BUILD = "unchanged", "retag", "build"
CHALLENGE = re.compile(r'([A-Za-z]+)="([^"]*)"')


class ArchiveRefused(Exception):
    """A check of the archive failed (module docstring); `reason` is one of `ARCHIVE_REASONS`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PublishError(Exception):
    """A call at the registry failed (module docstring)."""

    def __init__(self, call: str, reason: str) -> None:
        super().__init__(f"{call} {reason}")
        self.call = call
        self.reason = reason


@dataclass(frozen=True)
class Blob:
    digest: str
    size: int


@dataclass(frozen=True)
class Image:
    """The checked image of an archive: its manifest as written, the manifest's media type and digest, and the blobs
    it names (the configuration first)."""

    manifest: bytes
    media_type: str
    digest: str
    blobs: tuple[Blob, ...]


# -- the checks of the archive -------------------------------------------------------------------------------------


class _Counting:
    """A file read through: its size and SHA-256 as `tarfile` reads it."""

    def __init__(self, handle: IO[bytes]) -> None:
        self.handle = handle
        self.digest = hashlib.sha256()
        self.size = 0

    def read(self, size: int = -1) -> bytes:
        data = self.handle.read(size)
        self.digest.update(data)
        self.size += len(data)
        return data


def _members(stream: Any) -> Iterator[tuple[str, tarfile.TarInfo, tarfile.TarFile]]:
    """The entries of a tar stream with their normalized names (module docstring); `archive_entry` for any other."""
    seen: set[str] = set()
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            name = member.name.removeprefix("./").rstrip("/")
            allowed = (member.isdir() and name in DIRECTORIES) or (
                member.isreg() and (name in FILES or BLOB.fullmatch(name) is not None)
            )
            if not allowed or name in seen:
                raise ArchiveRefused("archive_entry")
            seen.add(name)
            yield name, member, archive


def _chunks(archive: tarfile.TarFile, member: tarfile.TarInfo) -> Iterator[bytes]:
    reader = archive.extractfile(member)
    assert reader is not None  # a regular file (`_members`)
    while piece := reader.read(CHUNK):
        yield piece


def _scan(path: Path) -> tuple[dict[str, int], bytes, int, str]:
    """Pass 1: every entry's name and type, every blob's digest and size, `index.json`, and the whole file's size and
    SHA-256."""
    blobs: dict[str, int] = {}
    index: bytes | None = None
    with path.open("rb") as handle:
        counting = _Counting(handle)
        for name, member, archive in _members(counting):
            if name == "index.json":
                if member.size > MANIFEST_MAX:
                    raise ArchiveRefused("archive_oversized")
                index = b"".join(_chunks(archive, member))
            elif name.startswith("blobs/sha256/"):
                digest = hashlib.sha256()
                for piece in _chunks(archive, member):
                    digest.update(piece)
                if digest.hexdigest() != name.rsplit("/", 1)[1]:
                    raise ArchiveRefused("archive_blob")
                blobs[f"sha256:{digest.hexdigest()}"] = member.size
        while counting.read(CHUNK):  # the rest of the file after the end of the tar, for the file's digest
            pass
    if index is None:
        raise ArchiveRefused("archive_index")
    return blobs, index, counting.size, counting.digest.hexdigest()


def _read(path: Path, digest: str, blobs: Mapping[str, int]) -> bytes:
    """One more pass: the content of the blob `digest`, which must exist and be at most `MANIFEST_MAX` bytes."""
    size = blobs.get(digest)
    if size is None:
        raise ArchiveRefused("archive_blob")
    if size > MANIFEST_MAX:
        raise ArchiveRefused("archive_oversized")
    wanted = f"blobs/sha256/{digest.removeprefix('sha256:')}"
    with path.open("rb") as handle:
        for name, member, archive in _members(handle):
            if name == wanted:
                return b"".join(_chunks(archive, member))
    raise ArchiveRefused("archive_blob")  # gone since the first pass


def _json(data: bytes, reason: str) -> dict[str, Any]:
    try:
        found = json.loads(data)
    except ValueError:
        raise ArchiveRefused(reason) from None
    if not isinstance(found, dict):
        raise ArchiveRefused(reason)
    return found


def _descriptor(value: object, blobs: Mapping[str, int]) -> tuple[str, str, int]:
    """`(media type, digest, size)` of a descriptor whose blob exists with that size; its platform, when it names one,
    is `linux/arm64`."""
    if not isinstance(value, dict):
        raise ArchiveRefused("archive_index")
    media, digest, size = value.get("mediaType"), value.get("digest"), value.get("size")
    if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
        raise ArchiveRefused("archive_index")
    if not isinstance(size, int) or isinstance(size, bool) or blobs.get(digest) != size:
        raise ArchiveRefused("archive_blob")
    platform = value.get("platform")
    if platform is not None and (
        not isinstance(platform, dict) or (platform.get("os"), platform.get("architecture")) != PLATFORM
    ):
        raise ArchiveRefused("archive_platform")
    return media if isinstance(media, str) else "", digest, size


def _one(index: Mapping[str, Any], blobs: Mapping[str, int]) -> tuple[str, str, int]:
    entries = index.get("manifests")
    if not isinstance(entries, list) or len(entries) != 1:
        raise ArchiveRefused("archive_index")
    return _descriptor(entries[0], blobs)


def check_archive(path: Path, *, size: int, sha256: str) -> Image:
    """The checked image of the archive `path` of `size` bytes and SHA-256 `sha256` (module docstring)."""
    try:
        blobs, index, found_size, found_digest = _scan(path)
        if (found_size, found_digest) != (size, sha256):
            raise ArchiveRefused("archive_mismatch")
        media, digest, _ = _one(_json(index, "archive_index"), blobs)
        if media in INDEXES:  # an index of one manifest is followed once
            media, digest, _ = _one(_json(_read(path, digest, blobs), "archive_index"), blobs)
        if media not in MANIFESTS:
            raise ArchiveRefused("archive_index")
        raw = _read(path, digest, blobs)
        manifest = _json(raw, "archive_index")
        if manifest.get("mediaType", media) != media:
            raise ArchiveRefused("archive_index")
        layers = manifest.get("layers")
        if not isinstance(layers, list):
            raise ArchiveRefused("archive_index")
        named = [_descriptor(item, blobs) for item in [manifest.get("config"), *layers]]
        config = _json(_read(path, named[0][1], blobs), "archive_platform")
        if (config.get("os"), config.get("architecture")) != PLATFORM:
            raise ArchiveRefused("archive_platform")
    except (OSError, tarfile.TarError, EOFError):
        raise ArchiveRefused("archive_unreadable") from None
    return Image(raw, media, digest, tuple(Blob(found, length) for _, found, length in named))


def blob_content(path: Path, wanted: set[str]) -> Iterator[tuple[str, Iterator[bytes]]]:
    """One pass over the archive: `(digest, chunks)` of every blob of `wanted`, in the order of the archive."""
    with path.open("rb") as handle:
        for name, member, archive in _members(handle):
            if name.startswith("blobs/sha256/"):
                digest = "sha256:" + name.rsplit("/", 1)[1]
                if digest in wanted:
                    yield digest, _chunks(archive, member)


# -- the registry ------------------------------------------------------------------------------------------------------


def _challenge(header: str | None) -> dict[str, str]:
    """The parameters of a `WWW-Authenticate: Bearer ...` header; empty for anything else."""
    if header is None or not header.lower().startswith("bearer "):
        return {}
    return {key.lower(): value for key, value in CHALLENGE.findall(header)}


def _status_reason(status: int) -> str:
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "denied"
    if status == 404:
        return "not_found"
    return "server" if status >= 500 else "invalid"


def _scope(image: str) -> str:
    return f"repository:{image}:pull,push"


@dataclass
class Publisher:
    """The calls at one registry (module docstring). Blocking: the controller runs it in a thread."""

    host: str
    token_host: str
    credential: Callable[[], tuple[str, str]]
    transport: httpx.BaseTransport | None = None
    clock: Callable[[], float] = time.monotonic
    timeout: float = TIMEOUT_S
    tokens: dict[str, tuple[str, float]] = field(default_factory=dict)
    """Image -> bearer token and until when it is used (memory only)."""

    def _client(self) -> httpx.Client:
        return Client(transport=self.transport, timeout=self.timeout, follow_redirects=False)

    def _url(self, image: str, rest: str) -> str:
        return f"https://{self.host}/v2/{image}/{rest}"

    def _token(
        self, client: httpx.Client, call: str, challenge: Mapping[str, str], scopes: Sequence[str]
    ) -> tuple[str, float]:
        """A bearer token from the realm of `challenge` for `scopes` and how long it is used (module docstring)."""
        realm = challenge.get("realm", "")
        parts = urlsplit(realm)
        if parts.scheme != "https" or parts.hostname != self.token_host or parts.port is not None:
            raise PublishError(call, "realm_refused")
        username, secret = self.credential()
        params: list[tuple[str, str | int | float | bool | None]] = [("scope", scope) for scope in scopes]
        if challenge.get("service"):
            params.insert(0, ("service", challenge["service"]))
        try:
            answer = client.get(realm, params=params, auth=(username, secret))
        except httpx.HTTPError:
            raise PublishError("token", "unreachable") from None
        if answer.status_code != 200:
            raise PublishError("token", _status_reason(answer.status_code))
        try:
            data = answer.json()
        except ValueError:
            raise PublishError("token", "invalid") from None
        if not isinstance(data, dict):
            raise PublishError("token", "invalid")
        token, expires = data.get("token") or data.get("access_token"), data.get("expires_in")
        if not isinstance(token, str) or not token:
            raise PublishError("token", "invalid")
        lifetime = expires if isinstance(expires, int) and not isinstance(expires, bool) and expires > 0 else 60
        return token, min(float(lifetime), TOKEN_KEEP_S) - TOKEN_MARGIN_S

    def _bearer(self, image: str) -> dict[str, str]:
        held = self.tokens.get(image)
        if held is None or held[1] <= self.clock():
            return {}
        return {"authorization": f"Bearer {held[0]}"}

    def _send(
        self,
        client: httpx.Client,
        call: str,
        image: str,
        method: str,
        url: str | httpx.URL,
        *,
        headers: Mapping[str, str] | None = None,
        content: bytes | Iterator[bytes] | None = None,
    ) -> httpx.Response:
        """One request; a `401` challenge is answered once (bytes or no body only: a stream cannot be sent again)."""
        try:
            answer = client.request(method, url, headers={**(headers or {}), **self._bearer(image)}, content=content)
            if answer.status_code == 401 and not isinstance(content, Iterator):
                challenge = _challenge(answer.headers.get("www-authenticate"))
                token, keep = self._token(client, call, challenge, [_scope(image)])
                self.tokens[image] = (token, self.clock() + keep)
                answer = client.request(
                    method, url, headers={**(headers or {}), "authorization": f"Bearer {token}"}, content=content
                )
        except httpx.HTTPError:
            raise PublishError(call, "unreachable") from None
        return answer

    def _manifest_digest(self, client: httpx.Client, image: str, reference: str, call: str) -> str | None:
        """The digest the registry names for the manifest of `reference`, None when it has none."""
        url = self._url(image, f"manifests/{reference}")
        answer = self._send(client, call, image, "HEAD", url, headers={"accept": ACCEPT})
        if answer.status_code == 404:
            return None
        if answer.status_code != 200:
            raise PublishError(call, _status_reason(answer.status_code))
        found = str(answer.headers.get("docker-content-digest", ""))
        if DIGEST.fullmatch(found) is None:
            raise PublishError(call, "invalid")
        return found

    def state(self, image: str, sha: str, tag: str) -> str:
        """`unchanged`, `retag` or `build` (module docstring)."""
        with self._client() as client:
            commit = self._manifest_digest(client, image, sha, "state")
            if commit is None:
                return BUILD
            channel = self._manifest_digest(client, image, tag, "state")
        return UNCHANGED if channel == commit else RETAG

    def _put_manifest(
        self, client: httpx.Client, call: str, *, image: str, reference: str, media: str, body: bytes, digest: str
    ) -> None:
        url = self._url(image, f"manifests/{reference}")
        answer = self._send(client, call, image, "PUT", url, headers={"content-type": media}, content=body)
        if answer.status_code != 201:
            raise PublishError(call, _status_reason(answer.status_code))
        named = answer.headers.get("docker-content-digest")
        if named is not None and named != digest:
            raise PublishError(call, "digest")

    def retag(self, image: str, sha: str, tag: str) -> None:
        """The manifest of the commit tag under the channel tag too (module docstring)."""
        with self._client() as client:
            url = self._url(image, f"manifests/{sha}")
            answer = self._send(client, "state", image, "GET", url, headers={"accept": ACCEPT})
            if answer.status_code != 200:
                raise PublishError("state", _status_reason(answer.status_code))
            body, media = answer.content, answer.headers.get("content-type", "").split(";")[0].strip()
            digest = "sha256:" + hashlib.sha256(body).hexdigest()
            if answer.headers.get("docker-content-digest") != digest or media not in MANIFESTS | INDEXES:
                raise PublishError("state", "digest")
            self._put_manifest(client, "channel", image=image, reference=tag, media=media, body=body, digest=digest)

    def _missing(self, client: httpx.Client, image: str, blobs: Sequence[Blob]) -> set[str]:
        missing: set[str] = set()
        for blob in blobs:
            answer = self._send(client, "blob", image, "HEAD", self._url(image, f"blobs/{blob.digest}"))
            if answer.status_code == 404:
                missing.add(blob.digest)
            elif answer.status_code != 200:
                raise PublishError("blob", _status_reason(answer.status_code))
        return missing

    def _upload(self, client: httpx.Client, image: str, digest: str, size: int, chunks: Iterator[bytes]) -> None:
        started = self._send(client, "upload", image, "POST", self._url(image, "blobs/uploads/"))
        location = started.headers.get("location")
        if started.status_code != 202:
            raise PublishError("upload", _status_reason(started.status_code))
        if not location:
            raise PublishError("upload", "invalid")
        target = httpx.URL(self._url(image, "blobs/uploads/")).join(location)
        if target.scheme != "https" or target.host != self.host or target.port is not None:
            raise PublishError("upload", "invalid")  # the token goes to the configured registry over https only
        answer = self._send(
            client,
            "upload",
            image,
            "PUT",
            target.copy_merge_params({"digest": digest}),
            headers={"content-type": "application/octet-stream", "content-length": str(size)},
            content=chunks,
        )
        if answer.status_code != 201:
            raise PublishError("upload", _status_reason(answer.status_code))

    def revision(self, image: str, tag: str) -> str | None:
        """The commit the image of `tag` names in its label `org.opencontainers.image.revision`
        (`agent_runner.ci.build.REVISION_LABEL`): the manifest of the tag and its configuration blob are read; None
        when the tag, a single manifest, its configuration or the label is missing (ADR-538 section 4c point 2)."""
        with self._client() as client:
            url = self._url(image, f"manifests/{tag}")
            answer = self._send(client, "state", image, "GET", url, headers={"accept": ACCEPT})
            if answer.status_code == 404:
                return None
            if answer.status_code != 200:
                raise PublishError("state", _status_reason(answer.status_code))
            try:
                manifest = json.loads(answer.content)
                digest = manifest["config"]["digest"]
            except (ValueError, KeyError, TypeError):
                return None
            if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
                return None
            config = self._send(client, "state", image, "GET", self._url(image, f"blobs/{digest}"))
            if config.status_code != 200:
                raise PublishError("state", _status_reason(config.status_code))
            try:
                found = json.loads(config.content)["config"]["Labels"][REVISION_LABEL]
            except (ValueError, KeyError, TypeError):
                return None
        return found if isinstance(found, str) and SHA.fullmatch(found) else None

    def _blobs(self, client: httpx.Client, image: str, archive: Path, checked: Image) -> None:
        """Every blob of `checked` the registry lacks, uploaded from `archive`."""
        sizes = {blob.digest: blob.size for blob in checked.blobs}
        missing = self._missing(client, image, checked.blobs)
        if missing:
            try:
                for digest, chunks in blob_content(archive, missing):
                    self._upload(client, image, digest, sizes[digest], chunks)
                    missing.discard(digest)
            except (OSError, tarfile.TarError, EOFError):
                raise PublishError("upload", "unreadable") from None
            if missing:
                raise PublishError("upload", "unreadable")  # gone from the archive since its check

    # -- the calls of an external image rule (ADR-538 section 4c, amendment of #1632) -------------------------------

    def digest_of(self, image: str, reference: str) -> str | None:
        """The digest the registry names for the manifest of `reference` (a tag or a digest), None without one."""
        with self._client() as client:
            return self._manifest_digest(client, image, reference, "state")

    def manifest(self, image: str, reference: str) -> tuple[bytes, str, str] | None:
        """`(body, media type, digest)` of the manifest of `reference`, None without one; the digest is the body's
        SHA-256, and a registry that names another one is refused (`state digest`)."""
        with self._client() as client:
            url = self._url(image, f"manifests/{reference}")
            answer = self._send(client, "state", image, "GET", url, headers={"accept": ACCEPT})
        if answer.status_code == 404:
            return None
        if answer.status_code != 200:
            raise PublishError("state", _status_reason(answer.status_code))
        body, media = answer.content, answer.headers.get("content-type", "").split(";")[0].strip()
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        named = answer.headers.get("docker-content-digest")
        if len(body) > MANIFEST_MAX or (named is not None and named != digest):
            raise PublishError("state", "digest")
        if reference.startswith("sha256:") and reference != digest:
            raise PublishError("state", "digest")
        return body, media, digest

    def blob(self, image: str, digest: str, limit: int = MANIFEST_MAX) -> bytes | None:
        """The content of the blob `digest`, at most `limit` bytes, None without one; content of another SHA-256 is
        refused (`state digest`)."""
        with self._client() as client:
            answer = self._send(client, "state", image, "GET", self._url(image, f"blobs/{digest}"))
        if answer.status_code == 404:
            return None
        if answer.status_code != 200:
            raise PublishError("state", _status_reason(answer.status_code))
        if len(answer.content) > limit or "sha256:" + hashlib.sha256(answer.content).hexdigest() != digest:
            raise PublishError("state", "digest")
        return answer.content

    def put_blob(self, image: str, data: bytes) -> str:
        """Upload `data` unless the registry holds it; its digest."""
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        with self._client() as client:
            if self._missing(client, image, [Blob(digest, len(data))]):
                self._upload(client, image, digest, len(data), iter([data]))
        return digest

    def put_manifest(self, image: str, reference: str, media: str, body: bytes) -> str:
        """Write the manifest `body` under `reference`; its digest."""
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        with self._client() as client:
            self._put_manifest(
                client, "manifest", image=image, reference=reference, media=media, body=body, digest=digest
            )
        return digest

    def publish_digest(self, image: str, archive: Path, checked: Image) -> None:
        """Push `checked` of `archive` under its digest only - no tag -, and confirm that the registry names it."""
        with self._client() as client:
            self._blobs(client, image, archive, checked)
            self._put_manifest(
                client,
                "manifest",
                image=image,
                reference=checked.digest,
                media=checked.media_type,
                body=checked.manifest,
                digest=checked.digest,
            )
            if self._manifest_digest(client, image, checked.digest, "confirm") != checked.digest:
                raise PublishError("confirm", "digest")

    def bind(self, image: str, digest: str, tag: str) -> None:
        """Write the immutable tag `tag` for the manifest `digest`: nothing when it names that manifest already, and
        refused (`channel bound`) when it names another one - such a tag is never written again."""
        with self._client() as client:
            current = self._manifest_digest(client, image, tag, "channel")
            if current == digest:
                return
            if current is not None:
                raise PublishError("channel", "bound")
            url = self._url(image, f"manifests/{digest}")
            answer = self._send(client, "channel", image, "GET", url, headers={"accept": ACCEPT})
            if answer.status_code != 200:
                raise PublishError("channel", _status_reason(answer.status_code))
            body, media = answer.content, answer.headers.get("content-type", "").split(";")[0].strip()
            if "sha256:" + hashlib.sha256(body).hexdigest() != digest or media not in MANIFESTS | INDEXES:
                raise PublishError("channel", "digest")
            self._put_manifest(client, "channel", image=image, reference=tag, media=media, body=body, digest=digest)

    def publish(self, image: str, archive: Path, checked: Image, sha: str, tag: str, *, channel: bool = True) -> None:
        """Push `checked` of `archive` under the commit tag `sha`, confirm it, then move `tag` (module docstring);
        without `channel` only the commit tag is written (the central executor's channel tag may not move, ADR-538
        section 4c point 2)."""
        with self._client() as client:
            self._blobs(client, image, archive, checked)
            for call, reference in (("manifest", sha), ("channel", tag))[: 2 if channel else 1]:
                if call == "channel" and self._manifest_digest(client, image, sha, "confirm") != checked.digest:
                    raise PublishError("confirm", "digest")  # the channel tag only after the commit tag is confirmed
                self._put_manifest(
                    client,
                    call,
                    image=image,
                    reference=reference,
                    media=checked.media_type,
                    body=checked.manifest,
                    digest=checked.digest,
                )
