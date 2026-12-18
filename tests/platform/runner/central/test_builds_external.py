"""The central executor's steps of an external image rule (ADR-538 section 4c, amendment of #1632;
`agent_runner.central.builds`): judge by the immutable revision tag, fetch the verified source with the recipe, and
publish only a checked image, by digest, signed, read back and verified, then the revision tag."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_runner.central import builds, external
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
    "signing": "images",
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


def steps(
    tmp_path: Path, reads: Reads, double: Any, *, signer: Any = lambda rule: KEY, git: Any = None
) -> builds.Steps:
    return builds.Steps(
        rules=builds.Rules(lambda found: found),
        spool=builds.Spool(tmp_path),
        reads=lambda rule: reads,
        registry=lambda rule: publisher(double, **({"host": "registry.test"})),
        git=git or external.Git(Remote()),
        signer=signer,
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


@pytest.mark.parametrize(
    ("reads", "git", "signer", "code"),
    [
        (Reads(files={}), None, None, external.RECIPE_MISSING),
        (
            Reads(
                files={
                    "images/lnurl/build.conf": CONF.replace(b"REVISION=1", b"REVISION=x"),
                    "images/lnurl/Dockerfile": DOCKERFILE,
                }
            ),
            None,
            None,
            external.CONF_INVALID,
        ),
        (Reads(), external.Git(Remote(f"{'b' * 40}\trefs/tags/0.28.3\n")), None, external.TAG_MOVED),
        (Reads(), None, "missing", builds.SIGNING_MISSING),
        (Reads(), None, "none", builds.SIGNING_MISSING),
    ],
)
def test_judge_refuses_what_could_not_be_published(
    tmp_path: Path, reads: Reads, git: Any, signer: Any, code: str
) -> None:
    def missing(rule: Mapping[str, Any]) -> Any:
        raise builds.Refused(builds.SIGNING_MISSING)

    found = steps(tmp_path, reads, registry(IMAGE), git=git, signer=missing if signer == "missing" else None)
    if signer is None:
        found.signer = lambda rule: KEY
    assert run(found, order("judge")) == ("error", code)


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


def test_publish_without_the_signing_key_publishes_nothing(tmp_path: Path) -> None:
    double = registry(IMAGE)
    found, value = published(tmp_path, double)
    found.signer = None
    assert run(found, value) == ("error", builds.SIGNING_MISSING)
    assert not double.manifests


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
