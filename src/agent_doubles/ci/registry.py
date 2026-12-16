"""A container registry with its token service as Docker Hub answers them (OCI distribution v2; standard library only).

`Registry.handle(method, url, headers, body=b"")` answers `(status, headers, body)`; `status` `TIMEOUT` stands for a
request that got no answer in time (the test's transport raises a timeout for it).

The token service at `https://<token_host>/token` (`GET`, HTTP basic with a username and a registry token of
`accounts`, parameters `service` and one or more `scope=repository:<image>:<actions>`): `401` for an unknown account,
else `200 {"token", "access_token", "expires_in", "issued_at"}`. The token is a JWT whose claim `access` names, per
requested image, the requested actions the account holds (`accounts[(username, token)]` -> images with `pull` and
`push`); an image it holds nothing of is left out, as Docker Hub does.

The registry at `https://<host>/v2/...` needs `Authorization: Bearer <token>` of that service with the action of the
request (`pull` for `GET` and `HEAD`, `push` for `POST` and `PUT`); otherwise `401` with `WWW-Authenticate: Bearer
realm="<realm>",service="<service>",scope="repository:<image>:pull,push"` (`error="insufficient_scope"` when the token
lacks the action):

- `GET /v2/`: `401` with the realm and service (no scope) without a valid token, else `200 {}`;
- `HEAD` and `GET /v2/<image>/blobs/<digest>`: `200` with its length (and the content for `GET`) when the blob
  exists, else `404`;
- `POST /v2/<image>/blobs/uploads/`: `202` with `Location` `https://<host>/v2/<image>/blobs/uploads/<id>?_state=<id>`
  as Docker Hub answers (only the path with `relative_location`);
- `PUT <location>&digest=<digest>`: the body must have that SHA-256 (`400 DIGEST_INVALID`), `201` with the blob's
  `Location` and `Docker-Content-Digest`; an unknown upload is `404`;
- `PUT /v2/<image>/manifests/<reference>`: a manifest media type (`415` otherwise), every blob it names must exist
  (`400 MANIFEST_BLOB_UNKNOWN`), `201` with `Docker-Content-Digest`; the reference (a tag) then names that manifest;
- `HEAD` and `GET /v2/<image>/manifests/<tag or digest>`: `200` with `Content-Type`, `Docker-Content-Digest` (and the
  body for `GET`), `404` when unknown.

`faults` lists one-shot answers by route key (`token`, `v2`, `blob`, `upload`, `upload_put`, `manifest_put`,
`manifest_head`, `manifest_get`, and `challenge` - the next request of an image, before its token is looked at, e.g. a
challenge that names another realm): `(status, body)` or `(status, body, headers)` instead of the normal answer (e.g.
`(500, {...})`, `(200, "not json")`, `(TIMEOUT, "")`, or `(201, {}, {"Docker-Content-Digest": <another digest>})` for a
write that names a wrong digest). Every request is journaled as `(method, host, path)`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

Answer = tuple[int, dict[str, str], bytes]
TIMEOUT = 0
MANIFEST_TYPES = frozenset(
    {
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    }
)
IMAGE = r"([a-z0-9._-]+/[a-z0-9._-]+)"
BLOB = re.compile(rf"/v2/{IMAGE}/blobs/(sha256:[0-9a-f]{{64}})")
UPLOADS = re.compile(rf"/v2/{IMAGE}/blobs/uploads/")
UPLOAD = re.compile(rf"/v2/{IMAGE}/blobs/uploads/([0-9a-f]+)")
MANIFEST = re.compile(rf"/v2/{IMAGE}/manifests/([A-Za-z0-9_][A-Za-z0-9_.:-]{{0,127}})")
SCOPE = re.compile(r"repository:([a-z0-9._/-]+):([a-z,]+)")


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


@dataclass
class Registry:
    host: str = "registry.test"
    token_host: str = "auth.registry.test"
    service: str = "registry.test"
    accounts: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    """`(username, registry token) -> images` it may pull and push."""
    blobs: dict[tuple[str, str], bytes] = field(default_factory=dict)
    """`(image, digest) -> content`."""
    manifests: dict[tuple[str, str], tuple[str, bytes]] = field(default_factory=dict)
    """`(image, digest) -> (media type, content)`."""
    tags: dict[tuple[str, str], str] = field(default_factory=dict)
    """`(image, tag) -> manifest digest`."""
    uploads: dict[str, str] = field(default_factory=dict)
    """Open uploads: `id -> image`."""
    issued: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    """Bearer tokens handed out: `token -> image -> actions`."""
    faults: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)
    journal: list[tuple[str, str, str]] = field(default_factory=list)
    token_requests: list[dict[str, list[str]]] = field(default_factory=list)
    """The parameters of every token request."""
    relative_location: bool = False
    """The `Location` of a started upload: absolute on `host` as Docker Hub answers it (default), or only its path, as
    the distribution specification also allows."""

    @property
    def realm(self) -> str:
        return f"https://{self.token_host}/token"

    @staticmethod
    def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> Answer:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        return status, {"content-type": "application/json", **(headers or {})}, data

    def _fault(self, key: str) -> Answer | None:
        queued = self.faults.get(key)
        if not queued:
            return None
        status, body, *rest = queued.pop(0)
        return self._json(status, body, rest[0] if rest else None)

    def tag(self, image: str, tag: str, media: str, manifest: bytes) -> str:
        """Put a manifest under a tag (the state a registry already has); its digest."""
        digest = _digest(manifest)
        self.manifests[(image, digest)] = (media, manifest)
        self.tags[(image, tag)] = digest
        return digest

    # -- the token service -------------------------------------------------------------------------------------------

    def _token(self, headers: dict[str, str], query: str) -> Answer:
        fault = self._fault("token")
        if fault is not None:
            return fault
        params = parse_qs(query)
        self.token_requests.append(params)
        auth = headers.get("authorization", "")
        try:
            username, _, secret = base64.b64decode(auth.removeprefix("Basic ")).decode().partition(":")
        except ValueError:
            username, secret = "", ""
        held = self.accounts.get((username, secret)) if auth.startswith("Basic ") else None
        if held is None:
            return self._json(401, {"details": "incorrect username or password"})
        access: dict[str, set[str]] = {}
        for scope in params.get("scope", []):
            match = SCOPE.fullmatch(scope)
            if match is not None and match.group(1) in held:
                access[match.group(1)] = set(match.group(2).split(",")) & {"pull", "push"}
        claims = {"access": [{"type": "repository", "name": name, "actions": sorted(a)} for name, a in access.items()]}
        token = f"{_b64({'alg': 'RS256', 'typ': 'JWT'})}.{_b64(claims)}.{secrets.token_hex(8)}"
        self.issued[token] = access
        return self._json(200, {"token": token, "access_token": token, "expires_in": 300, "issued_at": "2026-12-09"})

    # -- the registry ------------------------------------------------------------------------------------------------

    def _challenge(self, image: str | None, *, insufficient: bool = False) -> Answer:
        parts = [f'realm="{self.realm}"', f'service="{self.service}"']
        if image is not None:
            parts.append(f'scope="repository:{image}:pull,push"')
        if insufficient:
            parts.append('error="insufficient_scope"')
        return self._json(
            401, {"errors": [{"code": "UNAUTHORIZED"}]}, {"www-authenticate": "Bearer " + ",".join(parts)}
        )

    def _allowed(self, headers: dict[str, str], image: str, method: str) -> Answer | None:
        token = headers.get("authorization", "").removeprefix("Bearer ")
        access = self.issued.get(token)
        if access is None:
            return self._challenge(image)
        if ("pull" if method in ("GET", "HEAD") else "push") not in access.get(image, set()):
            return self._challenge(image, insufficient=True)
        return None

    def _put_manifest(self, image: str, reference: str, headers: dict[str, str], body: bytes) -> Answer:
        fault = self._fault("manifest_put")
        if fault is not None:
            return fault
        media = headers.get("content-type", "")
        if media not in MANIFEST_TYPES:
            return self._json(415, {"errors": [{"code": "MANIFEST_INVALID"}]})
        data = json.loads(body)
        named = [data.get("config", {}), *data.get("layers", []), *data.get("manifests", [])]
        known = set(self.blobs) | set(self.manifests)
        if any((image, item.get("digest")) not in known for item in named):
            return self._json(400, {"errors": [{"code": "MANIFEST_BLOB_UNKNOWN"}]})
        digest = self.tag(image, reference, media, body)
        return self._json(201, {}, {"docker-content-digest": digest, "location": f"/v2/{image}/manifests/{digest}"})

    def _get_manifest(self, method: str, image: str, reference: str) -> Answer:
        fault = self._fault("manifest_head" if method == "HEAD" else "manifest_get")
        if fault is not None:
            return fault
        digest = reference if reference.startswith("sha256:") else self.tags.get((image, reference), "")
        found = self.manifests.get((image, digest))
        if found is None:
            return self._json(404, {"errors": [{"code": "MANIFEST_UNKNOWN"}]})
        media, content = found
        answer = {"content-type": media, "docker-content-digest": digest, "content-length": str(len(content))}
        return 200, answer, b"" if method == "HEAD" else content

    def _route(  # noqa: PLR0911, PLR0912 - one return per route and answer
        self, method: str, path: str, query: str, headers: dict[str, str], body: bytes
    ) -> Answer:
        if path == "/v2/" and method == "GET":
            fault = self._fault("v2")
            if fault is not None:
                return fault
            token = headers.get("authorization", "").removeprefix("Bearer ")
            return self._json(200, {}) if token in self.issued else self._challenge(None)
        for pattern in (BLOB, UPLOADS, UPLOAD, MANIFEST):
            match = pattern.fullmatch(path)
            if match is None:
                continue
            image = match.group(1)
            refused = self._fault("challenge") or self._allowed(headers, image, method)
            if refused is not None:
                return refused
            if pattern is MANIFEST and method == "PUT":
                return self._put_manifest(image, match.group(2), headers, body)
            if pattern is MANIFEST and method in ("GET", "HEAD"):
                return self._get_manifest(method, image, match.group(2))
            if pattern is BLOB and method in ("HEAD", "GET"):
                fault = self._fault("blob")
                if fault is not None:
                    return fault
                blob = self.blobs.get((image, match.group(2)))
                if blob is None:
                    return self._json(404, {"errors": [{"code": "BLOB_UNKNOWN"}]})
                answer = {"content-length": str(len(blob)), "docker-content-digest": match.group(2)}
                return 200, answer, b"" if method == "HEAD" else blob
            if pattern is UPLOADS and method == "POST":
                fault = self._fault("upload")
                if fault is not None:
                    return fault
                ident = secrets.token_hex(8)
                self.uploads[ident] = image
                location = f"/v2/{image}/blobs/uploads/{ident}?_state={ident}"
                if not self.relative_location:  # Docker Hub names the whole URL on its own host
                    location = f"https://{self.host}{location}"
                return 202, {"location": location, "docker-upload-uuid": ident, "content-length": "0"}, b""
            if pattern is UPLOAD and method == "PUT":
                return self._finish_upload(image, match.group(2), query, body)
        return self._json(404, {"errors": [{"code": "NAME_UNKNOWN"}]})

    def _finish_upload(self, image: str, ident: str, query: str, body: bytes) -> Answer:
        fault = self._fault("upload_put")
        if fault is not None:
            return fault
        if self.uploads.get(ident) != image:
            return self._json(404, {"errors": [{"code": "BLOB_UPLOAD_UNKNOWN"}]})
        digest = parse_qs(query).get("digest", [""])[0]
        if _digest(body) != digest:
            return self._json(400, {"errors": [{"code": "DIGEST_INVALID"}]})
        del self.uploads[ident]
        self.blobs[(image, digest)] = body
        return 201, {"location": f"/v2/{image}/blobs/{digest}", "docker-content-digest": digest}, b""

    def handle(self, method: str, url: str, headers: dict[str, str], body: bytes = b"") -> Answer:
        parts = urlsplit(url)
        host = parts.hostname or ""
        self.journal.append((method, host, parts.path))
        lowered = {key.lower(): value for key, value in headers.items()}
        if host == self.token_host and parts.path == "/token" and method == "GET":
            return self._token(lowered, parts.query)
        if host != self.host:
            return self._json(404, {"message": "unknown host"})
        return self._route(method, parts.path, parts.query, lowered, body)
