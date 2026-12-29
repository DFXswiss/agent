"""The central executor's steps of an external image rule (ADR-538 section 4c, amendment of #1632;
`agent_runner.central.builds`): judge by the immutable revision tag, fetch the verified source with the recipe, and
publish only a checked image, by digest, signed, read back and verified, then the revision tag - every step with the
credentials of the executor device's secrets socket only, and nothing without them."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_runner.central import builds, credsocket, external
from agent_runner.ci import publish, signing

from ..ci.oci import facts, publisher, registry
from .test_external import CONF, DOCKERFILE, RECIPE, SOURCE, Remote, archive, github_tarball

HEAD = "a" * 40
BUILD_ID = "01a27e33-0000-7000-8000-0000000000b1"
IMAGE = "example-org/example-lnurl"
RULE: dict[str, Any] = {
    "kind": "external",
    "repo": "example-org/recipes",
    "branch": "develop",
    "path": "images/lnurl",
    "sources": [SOURCE],
    "registry": "registry.test",
    "image": IMAGE,
    "fail_on": "critical",
    "credentials": {
        "source": "socket",
        "app_id": 7,
        "token_host": "auth.registry.test",
        "registry_token": "REGISTRY_TOKEN",
        "registry_username": "REGISTRY_USERNAME",
        "signing_key": "IMAGE_SIGNING_KEY",
        "app_key": "BUILD_APP_KEY",
    },
    "max_bytes": 8 * 1024**3,
}
KEY = ec.generate_private_key(ec.SECP256R1())
TAG = "0.28.3-a2732768-r1"


def item() -> dict[str, Any]:
    return {"label": "lnurl", "version": 1, "removed": False, "rule": RULE}


@dataclass
class Reads:
    current: str | None = HEAD
    files: dict[str, bytes] = field(
        default_factory=lambda: {"images/lnurl/build.conf": CONF, "images/lnurl/Dockerfile": DOCKERFILE}
    )
    tarballs: list[str] = field(default_factory=list)

    async def head(self, repo: str, branch: str) -> str | None:
        return self.current

    async def compare(self, repo: str, base: str, head: str) -> str | None:
        return None

    async def contents(self, repo: str, sha: str, path: str) -> bytes | None:
        return self.files.get(path)

    async def tarball(self, repo: str, sha: str, target: Path, limit: int) -> int:
        self.tarballs.append(sha)
        github_tarball(target, RECIPE)
        return target.stat().st_size


def central_record(rule: Mapping[str, Any]) -> Any:
    raise AssertionError("an external rule never reads a central record")


def steps(tmp_path: Path, reads: Reads, double: Any, *, credentials: Any = "socket", git: Any = None) -> builds.Steps:
    """The steps with the socket's `Access` (`credentials`); the central records of the branch rules fail the test
    when an external rule touches them."""

    def socket(rule: Mapping[str, Any]) -> builds.Access:
        return builds.Access(reads=reads, registry=publisher(double, host="registry.test"), key=KEY)

    return builds.Steps(
        rules=builds.Rules(lambda found: found),
        spool=builds.Spool(tmp_path),
        reads=central_record,
        registry=central_record,
        git=git or external.Git(Remote()),
        credentials=socket if credentials == "socket" else credentials,
    )


def order(step: str, **over: Any) -> dict[str, Any]:
    return {"build_id": BUILD_ID, "rule": item(), "head": HEAD, "state": step, "step": step, **over}


def run(found: builds.Steps, value: Mapping[str, Any]) -> tuple[str, str | None]:
    return asyncio.run(found.run(value))


def test_judge_builds_a_new_revision_and_never_an_existing_one(tmp_path: Path) -> None:
    double = registry(IMAGE)
    assert run(steps(tmp_path, Reads(), double), order("judge")) == ("build", None)
    double.tag(IMAGE, TAG, publish.OCI_MANIFEST, b'{"schemaVersion": 2}')
    assert run(steps(tmp_path, Reads(), double), order("judge")) == ("unchanged", None)
    assert run(steps(tmp_path, Reads(current="b" * 40), double), order("judge")) == (builds.HEAD_MOVED, None)


def socket_refusing(code: str) -> Any:
    def refuse(rule: Mapping[str, Any]) -> Any:
        raise builds.Refused(code)

    return refuse


@pytest.mark.parametrize(
    ("reads", "git", "credentials", "code"),
    [
        (Reads(files={}), None, "socket", external.RECIPE_MISSING),
        (
            Reads(
                files={
                    "images/lnurl/build.conf": CONF.replace(b"REVISION=1", b"REVISION=x"),
                    "images/lnurl/Dockerfile": DOCKERFILE,
                }
            ),
            None,
            "socket",
            external.CONF_INVALID,
        ),
        (Reads(), external.Git(Remote(f"{'b' * 40}\trefs/tags/0.28.3\n")), "socket", external.TAG_MOVED),
        (Reads(), None, None, credsocket.UNAVAILABLE),  # no socket set up: nothing is judged
        (Reads(), None, socket_refusing(credsocket.UNAVAILABLE), credsocket.UNAVAILABLE),
        (Reads(), None, socket_refusing(credsocket.MISSING), credsocket.MISSING),
        (Reads(), None, socket_refusing(credsocket.INVALID), credsocket.INVALID),
    ],
)
def test_judge_refuses_what_could_not_be_published(
    tmp_path: Path, reads: Reads, git: Any, credentials: Any, code: str
) -> None:
    found = steps(tmp_path, reads, registry(IMAGE), git=git, credentials=credentials)
    assert run(found, order("judge")) == ("error", code)


@pytest.mark.parametrize("step", ["judge", "fetch", "publish"])
def test_every_step_without_the_socket_touches_nothing(tmp_path: Path, step: str) -> None:
    """Fail closed: without the socket's answer no step reads GitHub, the registry or a central record."""
    double, reads = registry(IMAGE), Reads()
    if step == "publish":
        _found, value = published(tmp_path, double)
    else:
        value = order(step)
    found = steps(tmp_path, reads, double, credentials=socket_refusing(credsocket.MISSING))
    assert run(found, value) == ("error", credsocket.MISSING)
    assert reads.tarballs == []
    assert not double.manifests
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


def test_the_socket_is_read_once_per_step(tmp_path: Path) -> None:
    calls: list[str] = []
    double = registry(IMAGE)
    found, value = published(tmp_path, double)
    socket = found.credentials
    assert socket is not None

    def counted(rule: Mapping[str, Any]) -> builds.Access:
        calls.append(str(rule["image"]))
        return socket(rule)

    found.credentials = counted
    assert run(found, value) == ("published", None)
    assert calls == [IMAGE]


def test_fetch_assembles_the_verified_source_and_the_recipe(tmp_path: Path) -> None:
    reads = Reads()
    assert run(steps(tmp_path, reads, registry(IMAGE)), order("fetch")) == ("fetched", None)
    assert reads.tarballs == [HEAD]
    assert (tmp_path / f"{BUILD_ID}.head").is_file()
    assert sorted(path.name for path in tmp_path.iterdir()) == [f"{BUILD_ID}.head"]
    moved = external.Git(Remote(f"{'b' * 40}\trefs/tags/0.28.3\n"))
    assert run(steps(tmp_path, reads, registry(IMAGE), git=moved), order("fetch")) == ("error", external.TAG_MOVED)
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


def published(tmp_path: Path, double: Any, **image: Any) -> tuple[builds.Steps, dict[str, Any]]:
    checked = archive(tmp_path / f"{BUILD_ID}.image", **image)
    size, sha = facts(tmp_path / f"{BUILD_ID}.image")
    del checked
    return steps(tmp_path, Reads(), double), order("publish", size=size, sha256=sha)


def test_publish_pushes_by_digest_signs_reads_back_and_binds_the_revision_tag(tmp_path: Path) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)
    assert run(found, value) == ("published", None)
    digest, tag = found.images[BUILD_ID]
    assert tag == TAG
    assert double.tags[(IMAGE, TAG)] == digest
    signing.verify(publisher(double), IMAGE, digest, KEY.public_key())
    assert run(found, value) == ("published", None)  # again: the same digest, nothing rewritten
    assert not any(name in ("latest", HEAD) for _image, name in double.tags)


def test_publish_refuses_an_image_that_fails_a_check(tmp_path: Path) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double, user="root")
    assert run(found, value) == ("failed", external.USER_ROOT)
    assert (IMAGE, TAG) not in double.tags
    assert not double.manifests


def test_publish_without_the_socket_publishes_nothing(tmp_path: Path) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)
    found.credentials = None
    assert run(found, value) == ("error", credsocket.UNAVAILABLE)
    assert not double.manifests


def test_an_upload_in_progress_reads_no_socket(tmp_path: Path) -> None:
    found = steps(tmp_path, Reads(), registry(IMAGE), credentials=socket_refusing(credsocket.UNAVAILABLE))
    builds.Spool(tmp_path).head(str(order("publish")["build_id"])).write_bytes(b"head")
    assert run(found, order("publish", state="upload")) == (builds.WAITING, None)


def test_a_revision_tag_bound_to_another_digest_is_never_moved(tmp_path: Path) -> None:
    double = registry(IMAGE)
    double.tag(IMAGE, TAG, publish.OCI_MANIFEST, b'{"schemaVersion": 2, "other": true}')
    found, value = published(tmp_path, double)
    assert run(found, value) == ("error", external.TAG_BOUND)


def test_a_race_on_the_revision_tag_is_bound_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)

    def bind(self: Any, image: str, digest: str, tag: str) -> None:
        raise publish.PublishError("channel", "bound")

    monkeypatch.setattr(publish.Publisher, "bind", bind)
    assert run(found, value) == ("error", external.TAG_BOUND)
    monkeypatch.setattr(
        publish.Publisher, "bind", lambda *args: (_ for _ in ()).throw(publish.PublishError("channel", "server"))
    )
    assert run(found, value) == (builds.UNREACHABLE, None)


@pytest.mark.parametrize("where", ["digest", "tag"])
def test_a_digest_the_registry_does_not_name_back_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)
    original = publish.Publisher.digest_of

    def digest_of(self: Any, image: str, reference: str) -> str | None:
        named = original(self, image, reference)
        wrong = (where == "digest" and reference.startswith("sha256:")) or (
            where == "tag" and reference == TAG and named is not None
        )
        return "sha256:" + "f" * 64 if wrong else named

    monkeypatch.setattr(publish.Publisher, "digest_of", digest_of)
    assert run(found, value) == ("error", builds.DIGEST_MISMATCH)


def test_a_signature_that_does_not_read_back_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)

    def verify(*args: Any) -> None:
        raise signing.SignatureInvalid(signing.SIGNATURE_INVALID)

    monkeypatch.setattr(signing, "verify", verify)
    assert run(found, value) == ("error", signing.SIGNATURE_INVALID)
    assert (IMAGE, TAG) not in double.tags
