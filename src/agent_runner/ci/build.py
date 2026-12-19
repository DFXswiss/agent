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

A central build whose rule names a build context directory or a Dockerfile path (ADR-865 amendment of 2026-12-18,
the hub's order `central_builds[].context` and `.dockerfile`) builds `--file <context>/<dockerfile>` from
`-- <context>` instead, with the labels `CONTEXT_LABEL` and `DOCKERFILE_LABEL` naming both (`inputs`); both are
relative paths inside the head that the rule's check admitted (`buildrule.path_fits`), checked here again
(`ValueError`), so the command never reads outside `/workspace`. The order that names them comes from the hub, which
signs nothing, so the central executor publishes the image only when its labels are those of the signed rule. Without
them the command is exactly the one above.

The area then copies `IMAGE_PATH` out of the VM, bounded by the repository's `build_max_bytes` (`COPY_SCRIPT`).
"""

from __future__ import annotations

import re
import shlex

from agent_runner.crypto.centralsecrets.buildrule import path_fits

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


DOCKERFILE = "Dockerfile"
"""The Dockerfile in the context when the rule names none."""
CONTEXT_LABEL = "swiss.dfx.build.context"
DOCKERFILE_LABEL = "swiss.dfx.build.dockerfile"
"""The image labels that name the build context directory and the Dockerfile a build used, written only when the rule
names one of them (`inputs`): the central executor compares them with the signed rule before it publishes and before
it takes an image of the commit as the rule's (ADR-865 section 7)."""


def inputs(context: str | None, dockerfile: str | None) -> dict[str, str]:
    """The labels `CONTEXT_LABEL` and `DOCKERFILE_LABEL` an image of a rule with this context directory and Dockerfile
    path carries: none without either, else both (the context `.` and the Dockerfile `Dockerfile` when absent)."""
    if context is None and dockerfile is None:
        return {}
    return {CONTEXT_LABEL: context if context is not None else ".", DOCKERFILE_LABEL: dockerfile or DOCKERFILE}


def _place(context: str | None, dockerfile: str | None) -> tuple[str, str, str]:
    """`(--file, further options, context)` of the build: `Dockerfile`, nothing and `.` without a context directory or
    Dockerfile path, else the checked relative paths, their labels (`inputs`) and `-- <context>`, so the context is
    never read as an option (module docstring); `ValueError` for a path that `path_fits` refuses."""
    if context is None and dockerfile is None:
        return DOCKERFILE, "", "."
    for name, value in (("context", context), ("dockerfile", dockerfile)):
        if value is not None and not path_fits(value):
            raise ValueError(name)
    root = context if context is not None else "."
    labels = "".join(f" --label {shlex.quote(f'{key}={value}')}" for key, value in inputs(context, dockerfile).items())
    return shlex.quote(f"{root}/{dockerfile or DOCKERFILE}"), labels, f"-- {shlex.quote(root)}"


def command(sha: str, *, context: str | None = None, dockerfile: str | None = None) -> str:
    """The fixed build command of the head `sha` (module docstring); `ValueError` for anything but a commit SHA or for
    a context directory or Dockerfile path out of form."""
    if SHA.fullmatch(sha) is None:
        raise ValueError("sha")
    file, labels, root = _place(context, dockerfile)
    image = shlex.quote(f"image={BUILDKIT_IMAGE}")
    return "\n".join(
        [
            "set -eu",
            "if ! docker buildx version >/dev/null 2>&1; then",
            "  apt-get update -q",
            "  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends docker-buildx",
            "fi",
            f"docker buildx rm {BUILDER} >/dev/null 2>&1 || true",
            f"docker buildx create --name {BUILDER} --driver docker-container --driver-opt {image} --use",
            f"rm -rf {IMAGE_DIR} && mkdir -p {IMAGE_DIR}",
            f"docker buildx build --platform {PLATFORM} --file {file} --build-arg GIT_COMMIT={sha}"
            f" --label {REVISION_LABEL}={sha}{labels} --provenance=false --output type=oci,dest={IMAGE_PATH} {root}",
        ]
    )
