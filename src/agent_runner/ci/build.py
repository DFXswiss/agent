"""The one command of an image build in a CI VM (ADR-865 section 3, spec 16 section 18.8): the platform defines it, the
repository never does. The CI area (`area.Area.build`) runs it in a fresh work VM of scope `ci` on the unpacked head of
the branch:

1. installs the distribution package `docker-buildx` when the work image has no Buildx plugin yet (the work image lists
   it since ADR-865, `images/workvm/provision.sh`);
2. creates a builder of the driver `docker-container` whose BuildKit image is pinned by digest (`BUILDKIT_IMAGE`, the
   value of `buildkit_image` in `images/versions.json`; a test keeps both equal);
3. `docker buildx build --platform linux/arm64 --file Dockerfile --build-arg GIT_COMMIT=<sha>
   --label org.opencontainers.image.revision=<sha> --provenance=false --output type=oci,dest=/var/agent-image/image.tar
   .` in `/workspace`: an OCI archive and nothing else - no push, no credential, base images pulled anonymously; the
   label names the built commit (`REVISION_LABEL`).

The area then copies `IMAGE_PATH` out of the VM, bounded by the repository's `build_max_bytes` (`COPY_SCRIPT`).

**The build of an external image rule** (`external_command`; ADR-538 section 4c, amendment of #1632). The head archive
the central executor assembled holds `source/` (the third party's source at the verified `COMMIT`) and `recipe/` (the
rule's recipe directory with `Dockerfile` and `build.conf`). The command:

1. reads `REPO`, `TAG` and `COMMIT` of `recipe/build.conf` as text (`KEY=VALUE`, never sourced) and stops unless each
   has its form;
2. builds as above with `--file recipe/Dockerfile` on the context `source`, `--platform linux/arm64` and the labels
   `org.opencontainers.image.source`, `.version` and `.revision` (`REPO`, `TAG`, `COMMIT`), and the build argument
   `CARGO_BUILD_JOBS` set to the VM's cores (a recipe that declares the argument builds with them; others ignore it);
3. installs `syft` and `grype` from their release archives, pinned by version and SHA-256 (`SYFT`, `GRYPE`), writes
   the SPDX SBOM of the OCI archive and the scan of that SBOM as JSON - the scan never stops the build: the central
   executor judges its findings against the rule's `fail_on`;
4. puts both into the OCI archive as blobs named by the index's annotations `SBOM_ANNOTATION` and `SCAN_ANNOTATION`
   (`EMBED_SCRIPT`), so the executor checks them with the image and nothing else leaves the VM.

No credential enters the VM: the tools, their vulnerability database and the base images are fetched anonymously.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

BUILDKIT_IMAGE = "moby/buildkit:v0.29.0@sha256:0039c1d47e8748b5afea56f4e85f14febaf34452bd99d9552d2daa82262b5cc5"
"""The BuildKit image of the builder, pinned by digest (`images/versions.json`, `buildkit_image`)."""
IMAGE_DIR = "/var/agent-image"
IMAGE_PATH = f"{IMAGE_DIR}/image.tar"
"""Where the command writes the OCI archive in the VM."""
PLATFORM = "linux/arm64"
BUILDER = "agent-ci"
COPY_SCRIPT = 'exec cat -- "$1"'
"""Writes the archive to standard output (`sh -c COPY_SCRIPT sh IMAGE_PATH`); the area bounds what it reads."""
SHA = re.compile(r"[0-9a-f]{40}")
REVISION_LABEL = "org.opencontainers.image.revision"
"""The image label that names the built commit: the central executor reads it from the commit a channel tag names
before it moves the tag, so the tag only moves forward along the branch (ADR-538 section 4c point 2)."""


SOURCE_LABEL = "org.opencontainers.image.source"
VERSION_LABEL = "org.opencontainers.image.version"
SBOM_ANNOTATION = "agent.dfx.swiss.sbom"
"""The annotation of the OCI index that names the digest of the SPDX SBOM blob of an external image."""
SCAN_ANNOTATION = "agent.dfx.swiss.scan"
"""The annotation of the OCI index that names the digest of the vulnerability scan blob of an external image."""


@dataclass(frozen=True)
class Tool:
    """A scanner of the external builds, pinned by version and the SHA-256 of its linux/arm64 release archive."""

    name: str
    version: str
    sha256: str

    @property
    def url(self) -> str:
        return (
            f"https://github.com/anchore/{self.name}/releases/download/v{self.version}/"
            f"{self.name}_{self.version}_linux_arm64.tar.gz"
        )


SYFT = Tool("syft", "1.58.0", "3d9c44f7ce58599d3bd81461dfec1db79d0df5590485376831b079896448b1e2")
GRYPE = Tool("grype", "0.124.0", "aa47fcf12b17facbb55c7d620ce2eb819e2bc4a2fd3f1b5a67c416532cb5f145")
SBOM_PATH = f"{IMAGE_DIR}/sbom.spdx.json"
SCAN_PATH = f"{IMAGE_DIR}/scan.json"
TOOLS_DIR = "/var/agent-tools"
EMBED_SCRIPT = r"""
import hashlib, io, json, os, sys, tarfile
image, sbom, scan, sbom_key, scan_key = sys.argv[1:6]
new = image + ".new"
with tarfile.open(image) as old, tarfile.open(new, "w", format=tarfile.PAX_FORMAT) as out:
    index = json.load(old.extractfile("index.json"))
    extra = []
    for key, path in ((sbom_key, sbom), (scan_key, scan)):
        data = open(path, "rb").read()
        digest = hashlib.sha256(data).hexdigest()
        index.setdefault("annotations", {})[key] = "sha256:" + digest
        extra.append(("blobs/sha256/" + digest, data))
    seen = set()
    for m in old.getmembers():
        name = m.name.removeprefix("./").rstrip("/")
        if name == "index.json":
            continue
        seen.add(name)
        out.addfile(m, old.extractfile(m) if m.isreg() else None)
    for name, data in extra:
        if name not in seen:
            info = tarfile.TarInfo(name); info.size = len(data); info.mode = 0o644
            out.addfile(info, io.BytesIO(data)); seen.add(name)
    raw = json.dumps(index).encode()
    info = tarfile.TarInfo("index.json"); info.size = len(raw); info.mode = 0o644
    out.addfile(info, io.BytesIO(raw))
os.replace(new, image)
"""
"""Rewrites the OCI archive with the SBOM and the scan as blobs, named by the index's annotations (module docstring,
point 4 of the external build); run as `python3 -I -c EMBED_SCRIPT <image> <sbom> <scan> <sbom key> <scan key>`."""
CONF_VALUES = {
    "REPO": r"^https://[A-Za-z0-9./_-]+$",
    "TAG": r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$",
    "COMMIT": r"^[0-9a-f]{40}$",
}
"""The forms the command checks before it uses a value of `build.conf` (the executor checked them already)."""


def _builder() -> list[str]:
    image = shlex.quote(f"image={BUILDKIT_IMAGE}")
    return [
        "set -eu",
        "if ! docker buildx version >/dev/null 2>&1; then",
        "  apt-get update -q",
        "  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends docker-buildx",
        "fi",
        f"docker buildx rm {BUILDER} >/dev/null 2>&1 || true",
        f"docker buildx create --name {BUILDER} --driver docker-container --driver-opt {image} --use",
        f"rm -rf {IMAGE_DIR} && mkdir -p {IMAGE_DIR}",
    ]


def command(sha: str) -> str:
    """The fixed build command of the head `sha` (module docstring); `ValueError` for anything but a commit SHA."""
    if SHA.fullmatch(sha) is None:
        raise ValueError("sha")
    return "\n".join(
        [
            *_builder(),
            f"docker buildx build --platform {PLATFORM} --file Dockerfile --build-arg GIT_COMMIT={sha}"
            f" --label {REVISION_LABEL}={sha} --provenance=false --output type=oci,dest={IMAGE_PATH} .",
        ]
    )


def _tool(tool: Tool) -> list[str]:
    archive = f"{TOOLS_DIR}/{tool.name}.tar.gz"
    return [
        f"curl -fsSL --proto '=https' -o {archive} {shlex.quote(tool.url)}",
        f"echo '{tool.sha256}  {archive}' | sha256sum -c --quiet -",
        f"tar -xzf {archive} -C {TOOLS_DIR} {tool.name}",
    ]


def external_command(sha: str) -> str:
    """The fixed build command of an external image rule at the recipe's head `sha` (module docstring, **The build of
    an external image rule**); `ValueError` for anything but a commit SHA."""
    if SHA.fullmatch(sha) is None:
        raise ValueError("sha")
    reads = [
        f'{name}=$(grep -E "^{name}=" recipe/build.conf | head -n 1 | cut -d= -f2-)'
        f' && printf "%s" "${name}" | grep -Eq {shlex.quote(pattern)}'
        for name, pattern in CONF_VALUES.items()
    ]
    labels = " ".join(
        f'--label {label}="${name}"'
        for label, name in ((SOURCE_LABEL, "REPO"), (VERSION_LABEL, "TAG"), (REVISION_LABEL, "COMMIT"))
    )
    return "\n".join(
        [
            *_builder(),
            "cd /workspace",
            *reads,
            f"docker buildx build --platform {PLATFORM} --file recipe/Dockerfile {labels}"
            f' --build-arg CARGO_BUILD_JOBS="$(nproc)"'
            f" --provenance=false --output type=oci,dest={IMAGE_PATH} source",
            f"rm -rf {TOOLS_DIR} && mkdir -p {TOOLS_DIR}",
            *_tool(SYFT),
            *_tool(GRYPE),
            f"{TOOLS_DIR}/syft scan oci-archive:{IMAGE_PATH} -o spdx-json={SBOM_PATH} -q",
            f"{TOOLS_DIR}/grype sbom:{SBOM_PATH} -o json --file {SCAN_PATH} -q",
            f"python3 -I -c {shlex.quote(EMBED_SCRIPT)} {IMAGE_PATH} {SBOM_PATH} {SCAN_PATH}"
            f" {SBOM_ANNOTATION} {SCAN_ANNOTATION}",
        ]
    )
