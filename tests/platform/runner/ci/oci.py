"""OCI image archives as `docker buildx build --output type=oci` writes them, and the registry double behind an httpx
transport, for the tests of image builds (ADR-865). No real image, no credential."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from agent_doubles.ci.registry import TIMEOUT, Registry
from agent_runner.ci.publish import OCI_INDEX, OCI_MANIFEST, Publisher

IMAGE = "example-org/example-api"
USERNAME = "example-ci"
TOKEN = "dckr_oat_example"
HOST = "registry.test"
TOKEN_HOST = "auth.registry.test"
LAYER_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"
CONFIG_TYPE = "application/vnd.oci.image.config.v1+json"

Entry = tuple[str, bytes | None]
"""A name and its content; None for a directory."""


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def descriptor(media: str, data: bytes, **extra: Any) -> dict[str, Any]:
    return {"mediaType": media, "digest": digest(data), "size": len(data), **extra}


def encode(data: Any) -> bytes:
    return json.dumps(data).encode()


def image_entries(
    *,
    os_name: str = "linux",
    architecture: str = "arm64",
    layers: Sequence[bytes] = (b"layer one", b"layer two"),
    manifest: dict[str, Any] | None = None,
    index: dict[str, Any] | None = None,
    nested: bool = False,
    labels: dict[str, str] | None = None,
) -> tuple[list[Entry], bytes]:
    """The entries of an archive and its manifest: `manifest` and `index` replace the generated ones; `labels` become
    the labels of the image's configuration."""
    settings: dict[str, Any] = {"os": os_name, "architecture": architecture, "rootfs": {"type": "layers"}}
    if labels is not None:
        settings["config"] = {"Labels": labels}
    config = encode(settings)
    body = manifest or {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": descriptor(CONFIG_TYPE, config),
        "layers": [descriptor(LAYER_TYPE, layer) for layer in layers],
    }
    raw = encode(body)
    blobs = [config, *layers, raw]
    top = {"schemaVersion": 2, "manifests": [descriptor(OCI_MANIFEST, raw)]}
    if nested:
        inner = encode(top)
        blobs.append(inner)
        top = {"schemaVersion": 2, "manifests": [descriptor(OCI_INDEX, inner)]}
    entries: list[Entry] = [("blobs", None), ("blobs/sha256", None)]
    entries += [(f"blobs/sha256/{digest(blob)[7:]}", blob) for blob in blobs]
    entries += [("oci-layout", b'{"imageLayoutVersion": "1.0.0"}'), ("index.json", encode(index or top))]
    return entries, raw


def write_tar(
    path: Path, entries: Sequence[Entry], *, trailing: bytes = b"", extra: Sequence[tarfile.TarInfo] = ()
) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        for info in extra:
            archive.addfile(info)
    path.write_bytes(buffer.getvalue() + trailing)


def facts(path: Path) -> tuple[int, str]:
    data = path.read_bytes()
    return len(data), hashlib.sha256(data).hexdigest()


def transport(registry: Registry) -> httpx.MockTransport:
    """The registry double behind httpx; its `TIMEOUT` becomes a timeout of the request."""

    def handle(request: httpx.Request) -> httpx.Response:
        status, headers, body = registry.handle(request.method, str(request.url), dict(request.headers), request.read())
        if status == TIMEOUT:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(status, headers=headers, content=body)

    return httpx.MockTransport(handle)


def registry(*images: str) -> Registry:
    double = Registry(host=HOST, token_host=TOKEN_HOST, service=HOST)
    double.accounts[(USERNAME, TOKEN)] = set(images or (IMAGE,))
    return double


def publisher(double: Registry, **changes: Any) -> Publisher:
    values: dict[str, Any] = {
        "host": HOST,
        "token_host": TOKEN_HOST,
        "credential": lambda: (USERNAME, TOKEN),
        "transport": transport(double),
    }
    values.update(changes)
    return Publisher(**values)
