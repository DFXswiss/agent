"""The external image rules at the central executor (ADR-538 section 4c, amendment of #1632;
`agent_runner.central.external`): build.conf, the Dockerfile's pins, the source tag, the recipe, the head archive and
the checks of the built image - each refusal fails closed with its code."""

from __future__ import annotations

import gzip
import io
import json
import subprocess
import tarfile
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from agent_runner.central import external
from agent_runner.central.builds import Refused
from agent_runner.ci import publish
from agent_runner.ci.build import REVISION_LABEL, SBOM_ANNOTATION, SCAN_ANNOTATION, SOURCE_LABEL, VERSION_LABEL

from ..ci.oci import CONFIG_TYPE, LAYER_TYPE, descriptor, digest, encode, facts, write_tar

SOURCE = "https://github.com/example-vendor/example-sdk.git"
COMMIT = "a273276885f94cdc52366b9c85993648cd1d7445"
IMAGE = "example-org/example-lnurl"
RULE: dict[str, Any] = {"sources": [SOURCE], "image": IMAGE, "path": "images/lnurl", "fail_on": "critical"}
CONF = f"# the source\nREPO={SOURCE}\nTAG=0.28.3\nCOMMIT={COMMIT}\nREVISION=1\nIMAGE={IMAGE}\n".encode()
PIN = "@sha256:" + "d" * 64
DOCKERFILE = f"""# a recipe
FROM rust:1.95.0-slim{PIN} AS builder
RUN apt-get update \\
    && cargo build --locked --release -p lnurl
FROM --platform=linux/arm64 debian:bookworm-slim{PIN}
COPY --from=builder /x /x
USER 10001:10001
""".encode()


def conf(**over: str) -> bytes:
    values = {"REPO": SOURCE, "TAG": "0.28.3", "COMMIT": COMMIT, "REVISION": "1", "IMAGE": IMAGE, **over}
    return "".join(f"{key}={value}\n" for key, value in values.items() if value != "-").encode()


# -- build.conf and the Dockerfile -----------------------------------------------------------------------------------


def test_build_conf_is_read_as_text_and_checked() -> None:
    found = external.parse_conf(CONF)
    assert found == external.Conf(SOURCE, "0.28.3", COMMIT, 1, IMAGE)
    assert external.revision_tag(found) == "0.28.3-a2732768-r1"
    external.check_conf(found, RULE)


def test_build_conf_comments_may_hold_any_text() -> None:
    """The real recipe at ccac3706 comments its keys in German (`Schlüssel`): a comment is any UTF-8
    text, while every value keeps its ASCII form."""
    commented = "# Quelle des Abbilds, eine Zeile je Schlüssel; nie per source gelesen.\n".encode() + CONF
    assert external.parse_conf(commented) == external.parse_conf(CONF)
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.parse_conf(b"# \xff\n" + CONF)  # no UTF-8


@pytest.mark.parametrize(
    "raw",
    [
        conf(COMMIT="a2732768"),  # a short SHA
        conf(COMMIT=COMMIT.upper()),
        conf(REVISION="0"),
        conf(REVISION="-"),  # a key missing
        conf(REPO="http://github.com/example-vendor/example-sdk.git"),
        conf(REPO="https://user:pw@github.com/example-vendor/example-sdk.git"),
        conf(TAG="$(id)"),
        conf(IMAGE="example-org/example-lnurl:0.28.3"),
        CONF + b"TAG=again\n",  # a key twice
        CONF + b"EXTRA=1\n",
        CONF + b"no separator\n",
        b"REPO= " + SOURCE.encode() + b"\n",
        "TAG=0.28.3é\n".encode(),
        b"x" * (external.CONF_BYTES + 1),
    ],
)
def test_build_conf_out_of_form_is_refused(raw: bytes) -> None:
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.parse_conf(raw)


def test_the_source_must_be_allowed_and_the_image_the_rules() -> None:
    other = external.parse_conf(conf(REPO="https://github.com/someone-else/fork.git"))
    with pytest.raises(Refused, match=external.SOURCE_NOT_ALLOWED):
        external.check_conf(other, RULE)
    with pytest.raises(Refused, match=external.CONF_IMAGE):
        external.check_conf(external.parse_conf(conf(IMAGE="example-org/other")), RULE)


def test_the_dockerfile_pins_every_base_and_locks_cargo() -> None:
    external.check_dockerfile(DOCKERFILE)
    external.check_dockerfile(b"FROM scratch" + PIN.encode() + b"\nRUN cargo install --frozen x\n")
    assert list(external.instructions("RUN a \\\n  b \\")) == [("RUN", "a   b")]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("FROM rust:1.95.0-slim\n", external.FROM_UNPINNED),
        ("FROM rust:latest@sha256:abc\n", external.FROM_UNPINNED),
        ("ARG BASE\nFROM ${BASE}\n", external.FROM_UNPINNED),
        (f"FROM rust{PIN} AS builder\nFROM other\n", external.FROM_UNPINNED),
        (f"FROM rust{PIN} builder\n", external.FROM_UNPINNED),
        ("FROM --platform=linux/arm64\n", external.FROM_UNPINNED),
        (f"FROM rust{PIN}\nRUN cargo build --release\n", external.CARGO_UNLOCKED),
        (f"FROM rust{PIN}\nRUN cargo build --locked -p a && cargo install b\n", external.CARGO_UNLOCKED),
        (f"FROM rust{PIN}\nRUN echo --locked; cargo b\n", external.CARGO_UNLOCKED),
    ],
)
def test_an_unpinned_base_or_an_unlocked_cargo_build_is_refused(text: str, code: str) -> None:
    with pytest.raises(Refused, match=code):
        external.check_dockerfile(text.encode())


def test_a_dockerfile_out_of_form_is_refused() -> None:
    for raw in (b"\xff\xfe", b"#" * (external.DOCKERFILE_BYTES + 1)):
        with pytest.raises(Refused, match=external.CONF_INVALID):
            external.check_dockerfile(raw)


def test_the_recipe_at_the_head() -> None:
    assert external.check_recipe(CONF, DOCKERFILE, RULE).commit == COMMIT
    for conf_raw, dockerfile_raw in ((None, DOCKERFILE), (CONF, None)):
        with pytest.raises(Refused, match=external.RECIPE_MISSING):
            external.check_recipe(conf_raw, dockerfile_raw, RULE)


# -- the source ------------------------------------------------------------------------------------------------------


def test_the_tag_resolves_peeled() -> None:
    annotated = f"{'b' * 40}\trefs/tags/0.28.3\n{COMMIT}\trefs/tags/0.28.3^{{}}\n"
    assert external.peeled(annotated, "0.28.3") == COMMIT
    assert external.peeled(f"{COMMIT}\trefs/tags/0.28.3\n", "0.28.3") == COMMIT
    assert external.peeled("", "0.28.3") is None


class Remote:
    """A source remote behind the git runner: the tag's listing and the commit a fetch checks out."""

    def __init__(self, listing: str = f"{COMMIT}\trefs/tags/0.28.3\n", head: str = COMMIT) -> None:
        self.listing, self.head = listing, head
        self.calls: list[tuple[tuple[str, ...], Path | None]] = []

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> str:
        self.calls.append((tuple(argv), cwd))
        if argv[0] == "ls-remote":
            return self.listing
        if argv[0] == "checkout" or "checkout" in argv:
            assert cwd is not None
            (cwd / "Cargo.lock").write_text("lock")
            (cwd / ".git").mkdir(exist_ok=True)
            (cwd / ".git" / "HEAD").write_text("ref")
        if argv[0] == "rev-parse":
            return self.head + "\n"
        return ""


def test_the_tag_must_name_the_commit() -> None:
    found = external.parse_conf(CONF)
    external.verify_tag(external.Git(Remote()), found)
    with pytest.raises(Refused, match=external.TAG_MOVED):
        external.verify_tag(external.Git(Remote(f"{'b' * 40}\trefs/tags/0.28.3\n")), found)
    with pytest.raises(Refused, match=external.TAG_MISSING):
        external.verify_tag(external.Git(Remote("")), found)


def test_the_fetch_checks_out_exactly_the_commit(tmp_path: Path) -> None:
    remote = Remote()
    external.Git(remote).fetch(SOURCE, COMMIT, tmp_path / "source")
    assert ("fetch", "-q", "--depth", "1", SOURCE, COMMIT) in [call for call, _ in remote.calls]
    with pytest.raises(Refused, match=external.COMMIT_MISMATCH):
        external.Git(Remote(head="c" * 40)).fetch(SOURCE, COMMIT, tmp_path / "other")


def test_git_runs_anonymously_over_https_only(tmp_path: Path) -> None:
    with pytest.raises(Refused, match="unreachable"):
        external.run_git(["ls-remote", "file:///nonexistent"], None)
    assert external.run_git(["init", "-q"], tmp_path) == ""
    assert (tmp_path / ".git").is_dir()


def test_a_git_that_does_not_run_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no git")

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(Refused, match="unreachable"):
        external.run_git(["version"], None)


# -- the recipe and the head archive ---------------------------------------------------------------------------------


def github_tarball(path: Path, files: dict[str, bytes], *, links: Sequence[str] = ()) -> None:
    """A tarball as GitHub's API sends it: one top directory."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        top = tarfile.TarInfo("example-org-recipes-abc1234")
        top.type = tarfile.DIRTYPE
        archive.addfile(top)
        for name, data in files.items():
            info = tarfile.TarInfo(f"example-org-recipes-abc1234/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(f"example-org-recipes-abc1234/{name}")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            archive.addfile(info)
    path.write_bytes(buffer.getvalue())


RECIPE = {
    "images/lnurl/Dockerfile": DOCKERFILE,
    "images/lnurl/build.conf": CONF,
    "images/lnurl/patches/one.patch": b"patch",
    "images/other/Dockerfile": b"FROM elsewhere\n",
    "README.md": b"readme",
}


def test_the_recipe_directory_is_extracted(tmp_path: Path) -> None:
    github_tarball(tmp_path / "t.tar.gz", RECIPE)
    files = external.extract_recipe(tmp_path / "t.tar.gz", "images/lnurl", tmp_path / "recipe")
    assert sorted(files) == ["Dockerfile", "build.conf", "patches/one.patch"]
    assert (tmp_path / "recipe" / "patches" / "one.patch").read_bytes() == b"patch"


@pytest.mark.parametrize(
    ("files", "links", "code"),
    [
        ({"images/lnurl/Dockerfile": DOCKERFILE}, (), external.RECIPE_MISSING),
        (RECIPE, ("images/lnurl/evil",), external.RECIPE_MISSING),
        ({**RECIPE, "images/lnurl/big": b"x" * (external.RECIPE_BYTES + 1)}, (), external.OVERSIZED),
    ],
)
def test_a_recipe_out_of_bounds_is_refused(
    tmp_path: Path, files: dict[str, bytes], links: Sequence[str], code: str
) -> None:
    github_tarball(tmp_path / "t.tar.gz", files, links=links)
    with pytest.raises(Refused, match=code):
        external.extract_recipe(tmp_path / "t.tar.gz", "images/lnurl", tmp_path / "recipe")


def test_a_name_that_leaves_the_tarball_is_never_taken() -> None:
    prefix = PurePosixPath("images/lnurl")
    assert external._inside("top/../images/lnurl/x", prefix) is None
    assert external._inside("top", prefix) is None
    assert external._inside("/abs/images/lnurl/x", prefix) is None


def tree(root: Path) -> None:
    (root / "source" / ".git").mkdir(parents=True)
    (root / "source" / ".git" / "config").write_text("secret-free but never shipped")
    (root / "source" / "Cargo.lock").write_text("lock")
    (root / "source" / "link").symlink_to("Cargo.lock")
    (root / "recipe").mkdir()
    (root / "recipe" / "Dockerfile").write_bytes(DOCKERFILE)


def test_the_head_archive_holds_the_source_and_the_recipe(tmp_path: Path) -> None:
    tree(tmp_path)
    size = external.head_archive(tmp_path / "source", tmp_path / "recipe", tmp_path / "h.tar.gz", 1024**2)
    assert size == (tmp_path / "h.tar.gz").stat().st_size
    with tarfile.open(tmp_path / "h.tar.gz") as archive:
        names = set(archive.getnames())
    assert {"build/source/Cargo.lock", "build/source/link", "build/recipe/Dockerfile"} <= names
    assert not any(".git" in name for name in names)


def test_a_head_archive_above_its_bound_is_refused_and_removed(tmp_path: Path) -> None:
    tree(tmp_path)
    (tmp_path / "source" / "big").write_bytes(bytes(range(256)) * 4096)
    with pytest.raises(Refused, match=external.OVERSIZED):
        external.head_archive(tmp_path / "source", tmp_path / "recipe", tmp_path / "h.tar.gz", 1024)
    assert not (tmp_path / "h.tar.gz").exists()


def test_assemble_checks_everything_before_the_archive(tmp_path: Path) -> None:
    github_tarball(tmp_path / "t.tar.gz", RECIPE)
    found, size = external.assemble(
        external.Git(Remote()),
        tmp_path / "t.tar.gz",
        {**RULE, "path": "images/lnurl"},
        work=tmp_path / "work",
        target=tmp_path / "head.tar.gz",
        limit=1024**2,
    )
    assert (found.commit, size) == (COMMIT, (tmp_path / "head.tar.gz").stat().st_size)
    assert not (tmp_path / "work").exists()
    with gzip.open(tmp_path / "head.tar.gz") as zipped, tarfile.open(fileobj=zipped) as archive:
        assert "build/recipe/build.conf" in archive.getnames()
    with pytest.raises(Refused, match=external.TAG_MOVED):
        external.assemble(
            external.Git(Remote(f"{'b' * 40}\trefs/tags/0.28.3\n")),
            tmp_path / "t.tar.gz",
            RULE,
            work=tmp_path / "work",
            target=tmp_path / "head2.tar.gz",
            limit=1024**2,
        )
    assert not (tmp_path / "work").exists()


# -- the image -------------------------------------------------------------------------------------------------------

SBOM = encode({"spdxVersion": "SPDX-2.3", "packages": [{"name": "lnurl"}]})


def scan(*severities: str) -> bytes:
    return encode({"matches": [{"vulnerability": {"id": f"CVE-{i}", "severity": s}} for i, s in enumerate(severities)]})


def archive(
    path: Path,
    *,
    user: str | None = "10001:10001",
    labels: dict[str, str] | None = None,
    sbom: bytes | None = SBOM,
    found_scan: bytes | None = None,
    annotate: bool = True,
) -> publish.Image:
    """An image archive of an external build with its SBOM and scan blobs, checked as the executor checks it."""
    inner: dict[str, Any] = {
        "Labels": labels
        if labels is not None
        else {REVISION_LABEL: COMMIT, VERSION_LABEL: "0.28.3", SOURCE_LABEL: SOURCE}
    }
    if user is not None:
        inner["User"] = user
    config = encode({"os": "linux", "architecture": "arm64", "config": inner, "rootfs": {"type": "layers"}})
    layer = b"layer"
    manifest = encode(
        {
            "schemaVersion": 2,
            "mediaType": publish.OCI_MANIFEST,
            "config": descriptor(CONFIG_TYPE, config),
            "layers": [descriptor(LAYER_TYPE, layer)],
        }
    )
    extra = [blob for blob in (sbom, found_scan if found_scan is not None else scan()) if blob is not None]
    index: dict[str, Any] = {"schemaVersion": 2, "manifests": [descriptor(publish.OCI_MANIFEST, manifest)]}
    if annotate:
        notes = {}
        if sbom is not None:
            notes[SBOM_ANNOTATION] = digest(sbom)
        if found_scan is not None or sbom is not None:
            notes[SCAN_ANNOTATION] = digest(found_scan if found_scan is not None else scan())
        index["annotations"] = notes
    blobs = [config, layer, manifest, *extra]
    entries: list[tuple[str, bytes | None]] = [("blobs", None), ("blobs/sha256", None)]
    entries += [(f"blobs/sha256/{digest(blob)[7:]}", blob) for blob in dict.fromkeys(blobs)]
    entries += [("oci-layout", b'{"imageLayoutVersion": "1.0.0"}'), ("index.json", json.dumps(index).encode())]
    write_tar(path, entries)
    size, sha = facts(path)
    return publish.check_archive(path, size=size, sha256=sha)


FOUND = external.Conf(SOURCE, "0.28.3", COMMIT, 1, IMAGE)


def test_a_clean_image_passes(tmp_path: Path) -> None:
    checked = archive(tmp_path / "i.tar", found_scan=scan("High", "medium", "Negligible", "Unknown"))
    external.check_image(tmp_path / "i.tar", checked, FOUND, "critical")


@pytest.mark.parametrize(
    ("changes", "fail_on", "code"),
    [
        ({"user": None}, "critical", external.USER_ROOT),
        ({"user": "root"}, "critical", external.USER_ROOT),
        ({"user": "0:0"}, "critical", external.USER_ROOT),
        ({"user": "ROOT:wheel"}, "critical", external.USER_ROOT),
        # Review 2: a uid the runtime parses as 0 (Go's `strconv.Atoi`), with or without a group
        ({"user": "00"}, "critical", external.USER_ROOT),
        ({"user": "000"}, "critical", external.USER_ROOT),
        ({"user": "+0"}, "critical", external.USER_ROOT),
        ({"user": "-0"}, "critical", external.USER_ROOT),
        ({"user": "0:10001"}, "critical", external.USER_ROOT),
        ({"user": " 00 :0"}, "critical", external.USER_ROOT),
        ({"user": "root:root"}, "critical", external.USER_ROOT),
        # Review 1 at 66451148: a named user is refused - uid 0 by the image's own /etc/passwd, or a harmless one
        ({"user": "toor"}, "critical", external.USER_ROOT),
        ({"user": "app:app"}, "critical", external.USER_ROOT),
        (
            {"labels": {REVISION_LABEL: "b" * 40, VERSION_LABEL: "0.28.3", SOURCE_LABEL: SOURCE}},
            "critical",
            external.LABEL_MISMATCH,
        ),
        ({"labels": {}}, "critical", external.LABEL_MISMATCH),
        ({"sbom": None}, "critical", external.SBOM_MISSING),
        ({"sbom": encode({"spdxVersion": "SPDX-2.3", "packages": []})}, "critical", external.SBOM_MISSING),
        ({"sbom": encode({"bomFormat": "CycloneDX", "components": []})}, "critical", external.SBOM_MISSING),
        ({"sbom": b"not json"}, "critical", external.SBOM_MISSING),
        ({"annotate": False}, "critical", external.SBOM_MISSING),
        ({"found_scan": encode({"no": "matches"})}, "critical", external.SCAN_MISSING),
        ({"found_scan": scan("bogus")}, "critical", external.SCAN_MISSING),
        ({"found_scan": encode({"matches": [{"vulnerability": None}]})}, "critical", external.SCAN_MISSING),
        ({"found_scan": scan("Critical")}, "critical", external.SCAN_FINDING),
        ({"found_scan": scan("High")}, "high", external.SCAN_FINDING),
        ({"found_scan": scan("low")}, "low", external.SCAN_FINDING),
    ],
)
def test_an_image_that_fails_a_check_is_refused(
    tmp_path: Path, changes: dict[str, Any], fail_on: str, code: str
) -> None:
    checked = archive(tmp_path / "i.tar", **changes)
    with pytest.raises(Refused, match=code):
        external.check_image(tmp_path / "i.tar", checked, FOUND, fail_on)


def test_a_cyclonedx_sbom_counts(tmp_path: Path) -> None:
    sbom = encode({"bomFormat": "CycloneDX", "components": [{"name": "lnurl"}]})
    checked = archive(tmp_path / "i.tar", sbom=sbom)
    external.check_image(tmp_path / "i.tar", checked, FOUND, "critical")


def test_the_small_readers() -> None:
    assert list(external.instructions("\n\nFROM x\n")) == [("FROM", "x")]
    assert external._sbom({"neither": "format"}) is False
    assert external._Bounded(io.BytesIO(), 1).writable()


def test_a_config_out_of_form_names_no_user(tmp_path: Path) -> None:
    checked = archive(tmp_path / "i.tar")
    assert external._json(None) is None
    assert external.findings(None) is None
    with pytest.raises(Refused, match=external.USER_ROOT):
        external.check_image(
            tmp_path / "i.tar", publish.Image(b"", "", "", (publish.Blob("sha256:" + "0" * 64, 1),)), FOUND, "critical"
        )
    assert checked.blobs


@pytest.mark.parametrize(
    "text",
    [
        f"FROM rust{PIN} AS builder\nCOPY --from=builder /x /x\n",
        f"FROM rust{PIN}\nFROM debian{PIN}\nCOPY --from=0 /x /x\n",  # a stage by its index
        f"FROM rust{PIN}\nCOPY --from=busybox{PIN} /bin/sh /bin/sh\n",
        f"FROM rust{PIN} AS b\nADD --from=b /x /x\n",
        f"FROM rust{PIN} AS b\nRUN --mount=type=bind,from=b,target=/s true\n",
        f"FROM rust{PIN}\nRUN --mount=type=cache,target=/root/.cargo true\n",  # a mount of no image
        f"# syntax=docker/dockerfile:1.12@sha256:{'e' * 64}\nFROM rust{PIN}\n",
        f"# a comment first\n# syntax=docker/dockerfile:1\nFROM rust{PIN}\n",  # no directive after a comment
        f"#escape=\\\nFROM rust{PIN}\n",  # the default escape
    ],
)
def test_images_taken_by_copy_mount_and_syntax_pinned_or_stages_pass(text: str) -> None:
    external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "text",
    [
        f"FROM rust{PIN}\nCOPY --from=busybox:latest /bin/sh /bin/sh\n",
        f"FROM rust{PIN}\nCOPY --from=$IMAGE /x /x\n",
        f"FROM rust{PIN}\nCOPY --from=1 /x /x\n",  # no stage of that index yet
        f"FROM rust{PIN}\nADD --from=alpine /x /x\n",
        f"FROM rust{PIN}\nRUN --mount=type=bind,from=alpine:3,target=/s true\n",
        f"FROM rust{PIN}\nRUN --mount=from=other,type=bind,target=/s true\n",
        "# syntax=docker/dockerfile:1\n" + f"FROM rust{PIN}\n",
        "# Syntax = docker/dockerfile:1.12\n" + f"FROM rust{PIN}\n",
        "FROM 0\n",  # an index is no image of a FROM
    ],
)
def test_an_unpinned_image_taken_by_copy_mount_or_syntax_is_refused(text: str) -> None:
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(text.encode())


# -- the frontend BuildKit runs (parser.DetectSyntax of BuildKit v0.29.0) ----------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "﻿# syntax=evil/frontend\n".encode() + f"FROM rust{PIN}\n".encode(),  # a BOM before the directive
        f"#!/usr/bin/env buildctl\n# syntax=evil/frontend\nFROM rust{PIN}\n".encode(),  # a first shebang line
        f"// syntax=evil/frontend\nFROM rust{PIN}\n".encode(),  # the C-style prefix
        f"//check=skip=all\n// SYNTAX = evil/frontend:1 extra\nFROM rust{PIN}\n".encode(),  # its value up to a blank
        f"# syntax=evil/frontend\r\nFROM rust{PIN}\r\n".encode(),  # a line end of `\r\n`
        f"#　syntax=evil/frontend\nFROM rust{PIN}\n".encode(),  # Go's unicode space after the prefix
    ],
)
def test_every_form_buildkit_takes_a_syntax_from_is_checked(raw: bytes) -> None:
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(raw)


def test_a_json_document_names_a_frontend_and_is_no_recipe() -> None:
    assert external.syntax_of('{"syntax": "evil/frontend"}') == "evil/frontend"
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(b'{"syntax": "evil/frontend"}')
    with pytest.raises(Refused, match=external.CONF_INVALID):  # a pinned frontend, still a JSON document
        external.check_dockerfile(f'{{"syntax": "docker/dockerfile:1{PIN}"}}'.encode())
    assert external.syntax_of('{"syntax": 1}') is None
    assert external.syntax_of('["syntax"]') is None


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (f"// syntax=docker/dockerfile:1.12{PIN}\nFROM rust{PIN}\n", f"docker/dockerfile:1.12{PIN}"),
        (f"#escape=\\\n# syntax = docker/dockerfile:1{PIN} \nFROM rust{PIN}\n", f"docker/dockerfile:1{PIN}"),
        (" # syntax=evil\nFROM a\n", None),  # a blank before the prefix: no directive for BuildKit
        ("# foo=bar\n# syntax=evil\n", None),  # an unknown key ends the directives
        ("# syntax=a\n# syntax=b\n", "a"),  # a key twice ends them, the first counts
        ("#check=skip=all\n//syntax=evil\n", None),  # the `//` pass starts at the first line again
        ("# 1syntax=evil\n", None),
        ("#!x", None),
        ("FROM a\n# syntax=evil\n", None),
        ("#escape=`", None),  # a document of directives only, none of them a syntax
    ],
)
def test_the_frontend_is_found_as_buildkit_finds_it(text: str, found: str | None) -> None:
    assert external.syntax_of(text) == found


def test_a_pinned_frontend_passes_and_a_dockerfile_needs_a_from() -> None:
    external.check_dockerfile(f"// syntax=docker/dockerfile:1.12{PIN}\nFROM rust{PIN}\n".encode())
    external.check_dockerfile(f"﻿# syntax=docker/dockerfile:1{PIN}\nFROM rust{PIN}\n".encode())
    for only in (f"# syntax=docker/dockerfile:1{PIN}\n", "# a comment only\n", ""):  # nothing a recipe builds
        with pytest.raises(Refused, match=external.CONF_INVALID):
            external.check_dockerfile(only.encode())


@pytest.mark.parametrize(
    "text",
    [
        # Review 1 at 5d6dd6dd: a backtick continues the line, so `COPY --from=alpine` is one unpinned instruction
        f"# escape=`\nFROM rust{PIN}\nCOPY `\n    --from=alpine /x /y\n",
        # the same with a backslash, which BuildKit no longer joins under that escape
        f"# escape=`\nFROM rust{PIN}\nCOPY \\\n    --from=alpine /x /y\n",
        f"#ESCAPE = `\nFROM rust{PIN}\n",  # any case, blank space around `=`
        f"# syntax=docker/dockerfile:1{PIN}\n# escape=`\nFROM rust{PIN}\n",  # after another directive
        f"// escape=`\nFROM rust{PIN}\n",
        f"#!/usr/bin/env buildctl\n# escape=`\nFROM rust{PIN}\n",
        f"#escape=\\\\\nFROM rust{PIN}\n",  # two backslashes: no escape BuildKit takes
        # Review 2 at d73d54d5: `parser.Parse` drops a line's leading space before it reads the escape directive
        # (`processLine` -> `trimLeadingWhitespace` -> `possibleParserDirective`), so each of these joins an unpinned
        # image into the instruction for BuildKit v0.29.0
        f" # escape=`\nFROM rust{PIN}\nCOPY `\n  --from=busybox /a /b\n",
        f"\t# escape=`\nFROM rust{PIN}\nRUN `\n  --mount=type=bind,from=alpine,target=/s true\n",
        f"﻿  # escape=`\nFROM rust{PIN}\nCOPY `\n  --from=busybox /a /b\n",  # a BOM, then blanks
        f"# syntax=docker/dockerfile:1{PIN}\n　# escape=`\nFROM rust{PIN}\n",  # Go's unicode space, second line
    ],
)
def test_an_escape_other_than_backslash_is_no_recipe(text: str) -> None:
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("", ("", [])),
        ("  ", ("", [])),
        ("/x /y", ("/x /y", [])),
        ('--from="a b" /x', ("/x", ["--from=a b"])),  # quotes group
        ("--from='a' /x", ("/x", ["--from=a"])),
        ("--from=a\\ b /x", ("/x", ["--from=a b"])),  # `\` takes the next byte, also a space
        ('--from="a\\"b"', ("", ['--from=a"b'])),
        ("--from=a\\", ("", ["--from=a"])),  # a `\` at the end is dropped
        ('--from="a\\', ("", ["--from=a"])),
        ("-- --from=a /x", (" --from=a /x", [])),  # `--` ends the flags
        ("--from=a --", ("", ["--from=a"])),
        ("--from=s\xa0y /x", ("y /x", ["--from=s\xc2"])),  # byte by byte: the second byte of NBSP is a space to Go
        ("--from=a\t--mount=b  /x", ("/x", ["--from=a", "--mount=b"])),
    ],
)
def test_the_flags_are_read_as_buildkit_reads_them(line: str, found: tuple[str, list[str]]) -> None:
    assert external.builder_flags(line) == found


def test_a_from_names_one_image_as_buildkit_reads_it() -> None:
    assert list(external.instructions("\\")) == []  # a continuation of nothing is no instruction
    for text in ("FROM --platform=linux/arm64\n", f"FROM --network=none rust{PIN}\n", f"FROM rust{PIN}\xa0AS b\n"):
        with pytest.raises(Refused, match=external.FROM_UNPINNED):
            external.check_dockerfile(text.encode())
    external.check_dockerfile(f"FROM --platform=linux/arm64 rust{PIN} AS b\nCOPY --from=b /x /y\n".encode())


def test_only_a_numeric_uid_other_than_zero_is_no_root() -> None:
    for user in ("10001", "10001:10001", "1", "1:0", "010001:010001", "2147483647", "10001:2147483647"):
        assert not external.is_root(user), user
    for user in ("", " ", "root", "Root", "0", "00", "+0", "-0", "0:0", "000:wheel", "0x0", "+10001", "10001 "):
        assert external.is_root(user), user
    # Review 1 at 66451148: a name maps to whatever uid the image's own /etc/passwd gives it
    # (`toor:x:0:0::/root:/bin/sh` with `USER toor` runs as root), so every name counts as root, also a harmless one
    for user in ("toor", "toor:0", "app", "app:0", "app:10001", "10001:app", "10001:"):
        assert external.is_root(user), user
    # a number the runtime cannot read as a uid or gid is looked up as a name instead
    for user in ("2147483648", "99999999999", "10001:2147483648", "10001:99999999999"):
        assert external.is_root(user), user


@pytest.mark.parametrize(
    "text",
    [
        # Review 2 at 937f40e0, each read by BuildKit v0.29.0 as an unpinned COPY --from=busybox or RUN --mount from=
        f"FROM rust{PIN}\nCOPY \\\n# a comment inside the continuation\n--from=busybox /x /y\n",
        f"FROM rust{PIN}\nCOPY \\\n\n--from=busybox /x /y\n",  # an empty line inside the continuation
        f"FROM rust{PIN}\nCOPY \\\n   \t\n--from=busybox /x /y\n",  # a line of space only
        f"FROM rust{PIN}\nRUN \\\n# c\n--mount=type=bind,from=busybox,target=/s true\n",
        f"FROM rust{PIN}\nRUN \\\n\n--mount=type=bind,from=busybox,target=/s true\n",
        f"FROM rust{PIN}\nCOPY\f--from=busybox /x /y\n",  # Python's splitlines splits at \f, BuildKit does not
        f"FROM rust{PIN}\nCOPY\v--from=busybox /x /y\n",
        f"FROM rust{PIN}\nCOPY\r--from=busybox /x /y\n",  # a lone \r
        f"FROM rust{PIN}\ncopy\t--from=busybox /x /y\r\n",
        # Review 1 at 66451148: BuildKit drops every trailing \r and \n of a line (`trimNewline`) before it looks for
        # the continuation, so `\` before \r\r still continues
        f"FROM rust{PIN}\nCOPY \\\r\r\n  --from=alpine /a /b\n",
        f"FROM rust{PIN}\nRUN \\\r\r\n  --mount=type=bind,from=alpine,target=/s true\n",
        f"FROM rust{PIN}\nCOPY \\\r\r\r\r\n\r\r\n# c\r\r\n  --from=alpine /a /b\r\r\n",
    ],
)
def test_every_line_buildkit_joins_is_checked(text: str) -> None:
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "text",
    [
        f"FROM rust{PIN}\nONBUILD COPY --from=busybox /x /y\n",  # an instruction inside another: no recipe
        f"FROM rust{PIN}\nonbuild RUN true\n",
        f"FROM rust{PIN}\nRUN <<EOF\ncargo build\nEOF\n",  # a heredoc's lines are no instructions to BuildKit
        f"FROM rust{PIN}\nCOPY <<EOF /x\nFROM busybox\nEOF\n",
    ],
)
def test_onbuild_and_heredocs_are_no_recipe(text: str) -> None:
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "text",
    [
        f'FROM rust{PIN}\nCOPY --fr"om"=busybox /x /y\n',
        f'FROM rust{PIN}\nRUN --mo"unt"=type=bind,from=alpine,target=/s true\n',
    ],
)
def test_a_flag_only_buildkit_reads_is_checked(text: str) -> None:
    """`_check_instruction` reads the flags twice (Review 2 at 66451148: a mutation that kept one reading survived).
    BuildKit's reading (`builder_flags`) finds a flag name in quotes that no word of the line shows."""
    assert external.builder_flags('--fr"om"=busybox /x /y')[1] == ["--from=busybox"]
    words = '--fr"om"=busybox /x /y'.split()  # noqa: SIM905 - the words `_check_instruction` reads
    assert not any(word.startswith("--from=") for word in words)
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "text",
    [
        f"FROM rust{PIN}\nCOPY -- --from=busybox /x /y\n",
        f"FROM rust{PIN}\nRUN -- --mount=from=alpine,target=/s true\n",
    ],
)
def test_a_flag_only_the_stricter_reading_finds_is_checked(text: str) -> None:
    """The other reading of `_check_instruction`: every word of the line, stricter than BuildKit, which takes a word
    after `--` for an argument (`builder_flags` reads no flag there)."""
    assert external.builder_flags("-- --from=busybox /x /y")[1] == []
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(text.encode())


def test_the_default_escape_and_a_comment_like_it_pass() -> None:
    external.check_dockerfile(f"# escape=\\\nFROM rust{PIN}\nCOPY \\\n    --from=0 /x /y\n".encode())
    external.check_dockerfile(f"FROM rust{PIN}\n# escape=`\n".encode())  # no directive after the first instruction
    external.check_dockerfile(f"# a comment\n# escape=`\nFROM rust{PIN}\n".encode())  # directives end at a comment
    external.check_dockerfile(f"  # escape=\\\nFROM rust{PIN}\n".encode())  # the default escape after blanks
    external.check_dockerfile(f"\n # escape=`\nFROM rust{PIN}\n".encode())  # directives end at an empty line


def test_an_index_is_no_image_of_a_from_even_after_a_stage() -> None:
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(f"FROM rust{PIN}\nFROM 0\n".encode())  # `0` names the first stage


# -- Review 2 of #1632 at c5e13e30 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # D1: BuildKit v0.29.0 reads each of these as a mount `from=alpine:latest` (`csvvalue.Fields`)
        f"FROM rust{PIN}\nRUN --mount='type=bind,\"from=alpine:latest\",target=/x' true\n",
        f'FROM rust{PIN}\nRUN --mount=type=bind,\\"from=alpine:latest\\",target=/x true\n',
        f'FROM rust{PIN}\nRUN --mount=\'"type=bind","from=alpine","target=/x"\' true\n',
        f'FROM rust{PIN}\nRUN --mount=\'type=bind,"from=a""b",target=/x\' true\n',  # `""`: `from=a"b`
        # BuildKit lower-cases the key of a mount field
        f"FROM rust{PIN}\nRUN --mount=type=bind,FROM=alpine:latest,target=/x true\n",
        f"FROM rust{PIN}\nRUN --mount=type=bind,From=alpine:latest,target=/x true\n",
    ],
)
def test_a_mount_is_read_as_buildkits_csv_and_its_key_in_any_case(text: str) -> None:
    with pytest.raises(Refused, match=external.FROM_UNPINNED):
        external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "spec",
    [
        'type=bind,from="alpine",target=/x',  # a `"` inside an unquoted field: BuildKit's bare quote
        '"from=alpine"x,target=/x',  # text after a closing `"`
        '"from=alpine,target=/x',  # a quote that never closes
        ' "from=alpine",target=/x',  # a quote after a blank (no leading space is trimmed)
    ],
)
def test_a_mount_spec_buildkit_cannot_read_is_no_recipe(spec: str) -> None:
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.check_dockerfile(f"FROM rust{PIN}\nRUN --mount='{spec}' true\n".encode())


def test_the_fields_of_a_mount_spec() -> None:
    assert external.mount_fields('a,"b,c","""",d') == ["a", "b,c", '"', "d"]
    assert external.mount_fields("a,") == ["a", ""]
    assert external.mount_fields('"",x') == ["", "x"]
    assert external.mount_fields("") == [""]
    pinned = f"FROM rust{PIN}\nRUN --mount='type=bind,\"from=busybox{PIN}\",target=/x' true\n"
    external.check_dockerfile(pinned.encode())
    external.check_dockerfile(f'FROM rust{PIN}\nRUN --mount=\'"type=cache","target=/a,b"\' true\n'.encode())


@pytest.mark.parametrize(
    "text",
    [
        # D3: the exec form runs cargo as well
        f'FROM rust{PIN}\nRUN ["cargo", "build", "--release"]\n',
        f'FROM rust{PIN}\nRUN ["carg\\u006f", "install", "x"]\n',  # an escape of JSON
        f'FROM rust{PIN}\nRUN --mount=type=cache,target=/r ["cargo","build"]\n',
        f'FROM rust{PIN}\nRUN ["sh", "-c", "cargo build --locked && cargo b"]\n',
        # Review 1 of #1771: BuildKit drops the leading space of `unicode.IsSpace` before it reads the JSON
        f'FROM rust{PIN}\nRUN \u3000["cargo","build"]\n',
        f'FROM rust{PIN}\nRUN \xa0["cargo","build"]\n',
        f'FROM rust{PIN}\nRUN --mount=type=cache,target=/r \u2003["cargo","install","x"]\n',
        f'FROM rust{PIN}\nRUN ["cargo","-q","build"]\n',
        # Review 1 of #1771 at 9d5963cf: a `--locked` outside the command that builds
        f'FROM rust{PIN}\nRUN ["sh","-c","cargo build","--locked"]\n',  # an argument of the shell, not of cargo
        f'FROM rust{PIN}\nRUN ["/bin/bash","-ec","cargo build","--locked"]\n',
        f'FROM rust{PIN}\nRUN sh -c "cargo build" --locked\n',
        f"FROM rust{PIN}\nRUN cargo build # --locked\n",
        f"FROM rust{PIN}\nRUN cargo build | tee --locked\n",
        f"FROM rust{PIN}\nRUN cargo build & echo --locked\n",
        # Review 1 of #1771 at 838ba3ea: `-c` takes no argument, and a shell may come after other words
        f"FROM rust{PIN}\nRUN sh -c -- 'cargo build'\n",
        f"FROM rust{PIN}\nRUN sh -c -e 'cargo build'\n",
        f"FROM rust{PIN}\nRUN bash -c -x 'cargo build'\n",
        f"FROM rust{PIN}\nRUN sh -c -o pipefail 'cargo build'\n",
        f'FROM rust{PIN}\nRUN ["sh","-c","--","cargo build"]\n',
        f"FROM rust{PIN}\nRUN env sh -c 'cargo build' --locked\n",
        f"FROM rust{PIN}\nRUN zsh -c 'cargo build' --locked\n",
        f"FROM rust{PIN}\nRUN 'sh' -c 'cargo build' --locked\n",
        f"FROM rust{PIN}\nRUN sh -c 'echo; cargo build' --locked\n",  # a separator inside the script's quotes
        f'FROM rust{PIN}\nRUN cargo build "x --locked y"\n',  # one argument, not the flag
        f'FROM rust{PIN}\nRUN ["cargo","build","x --locked"]\n',
        # Review 1 of #1771 at 69a90092: a word taken for a shell or a `c` option that is none hides nothing
        f"FROM rust{PIN}\nRUN X=/a/sh cargo build -pcore\n",
        f"FROM rust{PIN}\nRUN SHELL=/bin/sh cargo +nightly build -Zbuild-std=core,alloc\n",
        f'FROM rust{PIN}\nRUN ["env","X=/a/sh","cargo","build","-pcore"]\n',
        f"FROM rust{PIN}\nRUN /tools/sh cargo build -pcore\n",  # between a word taken for a shell and its option
        f'FROM rust{PIN}\nRUN ["/tools/sh","cargo","build","-pcore"]\n',
        f'FROM rust{PIN}\nRUN cargo build --target-dir "a --locked\n',  # quotes that do not close
        # ... and bash's `$'...'` reads `\'` as a quote, so these words cannot be read and their `--locked` is no proof
        f"FROM rust{PIN}\n" + r"RUN cargo build --target-dir $'a\' --locked '" + "\n",
        f"FROM rust{PIN}\n" + r"""RUN bash -c "cargo build --target-dir \$'a\\' --locked '" """ + "\n",
        f"FROM rust{PIN}\n" + r"""RUN ["bash","-c","cargo build --target-dir $'a\\' --locked '"]""" + "\n",
        f"FROM rust{PIN}\n" + r"RUN cargo build $'a\' --locked 'b'" + "\n",  # quotes that close for POSIX
        # Review 1 of #1771 at f6e61b63: a `--locked` the shell takes as a file name or expands away
        f"FROM rust{PIN}\nRUN cargo build > --locked\n",
        f"FROM rust{PIN}\nRUN cargo build 2> --locked\n",
        f"FROM rust{PIN}\nRUN cargo build ${{UNSET+ --locked }}\n",
        f"FROM rust{PIN}\nRUN cargo build $(true --locked )\n",
        f"FROM rust{PIN}\nRUN cargo build `true --locked `\n",
        f"FROM rust{PIN}\nRUN sh -c 'cargo build > --locked'\n",
        # the literal contract: an expansion in a cargo build's command cannot prove the lock, wherever it stands
        f"FROM rust{PIN}\nRUN cargo build --locked --release -j $(nproc)\n",
        f"FROM rust{PIN}\nRUN cargo build --locked -j $JOBS\n",
        # Review 1 of #1798: a program running a split string runs cargo, and env is no cargo
        f"FROM rust{PIN}\nRUN env --split-string=cargo build\n",
        f"FROM rust{PIN}\nRUN env -Scargo build\n",
        f"FROM rust{PIN}\nRUN env --split-string=cargo build --locked\n",
        # Review 1 of #1798 at 8ffab58a: cargo glued into an option word of a wrapper
        f"FROM rust{PIN}\nRUN env -vScargo build\n",
        f"FROM rust{PIN}\nRUN env -Scargo\\\\_build\n",  # env -S reads `\_` as a blank
        f"FROM rust{PIN}\nRUN su -ccargo\\ build\n",
        f"FROM rust{PIN}\nRUN env -iScargo build\n",
        f"FROM rust{PIN}\nRUN env -S/usr/local/cargo/bin/cargo\\\\_build\n",
        f"FROM rust{PIN}\nRUN su -c/usr/local/cargo/bin/cargo\\ build\n",
        # Review 1 of #1798 at 72ce9ee1: env -S turns `\_` into a blank
        f"FROM rust{PIN}\nRUN env -S cargo\\\\_build\n",
        f"FROM rust{PIN}\nRUN env -S cargo\\\\_b\n",
        f"FROM rust{PIN}\nRUN env --split-string cargo\\\\_install\\\\_x\n",
        # Review 2 of #1798: the shell puts the subcommand together after a literal cargo
        f"FROM rust{PIN}\nRUN cargo bu''ild --release\n",
        f"FROM rust{PIN}\nRUN cargo bu\\ild\n",
        f'FROM rust{PIN}\nRUN cargo bui"l"d\n',
        f"FROM rust{PIN}\nRUN cargo ${{X:-build}}\n",
        f"FROM rust{PIN}\nRUN cargo ${{X-b}}\n",
        f"FROM rust{PIN}\nARG SUB=build\nRUN cargo $SUB\n",
        f"FROM rust{PIN}\nRUN cargo i''nstall foo\n",
        f'FROM rust{PIN}\nRUN ["sh","-c","cargo bu\'\'ild"]\n',
        # ... and so, fail closed, any non-literal character after cargo in its command, also without a build
        f'FROM rust{PIN}\nRUN cargo fetch --manifest-path "$D/Cargo.toml"\n',
        f'FROM rust{PIN}\nRUN echo "installing cargo"\n',
        # Review 2 of #1806: the redirections &> and &>> stay in their command, and ~ is the value of HOME
        f"FROM rust{PIN}\nRUN cargo &>/dev/null build --release\n",
        f"FROM rust{PIN}\nRUN cargo &>>log install foo\n",
        f'FROM rust{PIN}\nSHELL ["/bin/bash", "-c"]\nRUN cargo &>/dev/null build --release\n',
        f'FROM rust{PIN}\nSHELL ["/bin/bash", "-c"]\nRUN cargo &>>log install foo\n',
        f"FROM rust{PIN}\nENV HOME=build\nRUN cargo ~\n",
        f"FROM rust{PIN}\nRUN export HOME=build && cargo ~ --release\n",
        f"FROM rust{PIN}\nRUN export HOME=install && cargo ~ ripgrep\n",
        f'FROM rust{PIN}\nENV HOME=build\nRUN ["sh","-c","cargo ~"]\n',
    ],
)
def test_an_unlocked_cargo_build_of_the_exec_form_is_refused(text: str) -> None:
    with pytest.raises(Refused, match=external.CARGO_UNLOCKED):
        external.check_dockerfile(text.encode())


def test_a_locked_cargo_build_of_the_exec_form_passes() -> None:
    external.check_dockerfile(f'FROM rust{PIN}\nRUN ["cargo", "build", "--locked", "--release"]\n'.encode())
    assert external.locked_literally(["CARGO_HOME=/c", "/usr/local/cargo/bin/cargo", "-q", "build", "--locked"])
    assert external.locked_literally(["cargo", "+nightly", "install", "--frozen", "x"])
    assert not external.locked_literally(["cargo", "--locked", "build"])  # before the subcommand
    assert not external.locked_literally(["env", "cargo", "build", "--locked"])  # another program runs cargo
    assert not external.locked_literally(["X=/a/sh", "cargo", "fetch", "--locked"])  # no build
    assert not external.locked_literally([])
    external.check_dockerfile(f'FROM rust{PIN}\nRUN \u3000["cargo","build","--locked"]\n'.encode())
    external.check_dockerfile(f'FROM rust{PIN}\nRUN \xa0["cargo","-q","build","--frozen"]\n'.encode())
    assert external.exec_words(' ["a", "b"]') == ["a", "b"]
    assert external.exec_words('\u3000\xa0\x85["a"]') == ["a"]
    for arguments in ('["a", 1]', "[a", "echo [x]", '{"a": 1}'):
        assert external.exec_words(arguments) is None


@pytest.mark.parametrize(
    ("command", "locked"),
    [
        # Review 1 of #1771: cargo's global options before the subcommand
        ("cargo -q build", None),
        ("cargo --color never build --release", None),
        ("cargo -v -Z unstable-options b", None),
        ("cargo +nightly -q install x", None),
        ("/usr/local/cargo/bin/cargo --config net.retry=2 build", None),
        # Review 1 of #1771 at 9d5963cf: a `--locked` of another command, of the shell or in a comment
        ('sh -c "cargo build" --locked', "cargo build --locked"),
        ("cargo build # --locked", "cargo build --locked"),
        ("cargo build | tee --locked", "cargo build --locked | tee log"),
        ("cargo -q b & wait --locked", "cargo -q b --locked & wait"),
    ],
)
def test_a_cargo_build_after_global_options_needs_locked(command: str, locked: str | None) -> None:
    with pytest.raises(Refused, match=external.CARGO_UNLOCKED):
        external.check_dockerfile(f"FROM rust{PIN}\nRUN {command}\n".encode())
    external.check_dockerfile(f"FROM rust{PIN}\nRUN {locked or command + ' --locked'}\n".encode())


@pytest.mark.parametrize("form", ["shell", "exec", "locked", "late"])
def test_a_dockerfile_of_cargo_words_at_its_bound_is_checked(form: str) -> None:
    """Review 2 of #1771: the check runs in the executor's event loop, so a Dockerfile of `cargo ` words at the full
    `DOCKERFILE_BYTES` must not take quadratic time (on 4 cores the lazy `cargo.*?build` of 1d9930ea took
    76.4 s on the shell form and 43.4 s on the exec form, `cargo_build` 0.011 and 0.008 s). One literal command of
    locked builds at the same size is read as well, and so is a command whose only character the literal contract
    excludes stands at its end (Review 2 of #1798: refused). The time is printed and judged by no test (ADR-3753)."""
    head = f"FROM rust{PIN}\nRUN "
    room = external.DOCKERFILE_BYTES - len(head) - 1
    if form == "shell":
        text = head + "cargo " * (room // 6) + "\n"
    elif form == "exec":
        text = head + "[" + ",".join(['"cargo"'] * ((room - 2) // 8)) + "]\n"
    elif form == "locked":
        text = head + "cargo build --locked " * (room // 21) + "\n"
    else:
        text = head + "cargo " * (room // 6 - 1) + "'\n"
    raw = text.encode()
    assert external.DOCKERFILE_BYTES - 32 <= len(raw) <= external.DOCKERFILE_BYTES
    start = time.perf_counter()
    if form == "late":
        with pytest.raises(Refused, match=external.CARGO_UNLOCKED):
            external.check_dockerfile(raw)
    else:
        external.check_dockerfile(raw)  # no build after any `cargo`, or a locked one
    print(f"check_dockerfile of the {form} form: {(time.perf_counter() - start) * 1000:.1f} ms")


@pytest.mark.parametrize("space", [" ", "\t"])
@pytest.mark.parametrize("prefix", ["#", "//"])
def test_a_directive_line_at_the_bound_is_read(prefix: str, space: str) -> None:
    """Review 1 of #1771 at 9d5963cf: the directive pattern with `fullmatch` backtracked quadratically over the inner
    space of a value (one line `#a=x`, then spaces, then `y`: about 275 s at `DOCKERFILE_BYTES`, read up to ten times
    per check in the executor's event loop). `directive` reads it in linear time; the time is printed and judged by no
    test (ADR-3753)."""
    head = f"{prefix}a=x"
    raw = (head + space * (external.DOCKERFILE_BYTES - len(head) - 1) + "y").encode()
    assert len(raw) == external.DOCKERFILE_BYTES
    start = time.perf_counter()
    with pytest.raises(Refused):  # no known directive and no `FROM`
        external.check_dockerfile(raw)
    print(f"check_dockerfile of a directive line of {space!r}: {(time.perf_counter() - start) * 1000:.1f} ms")


def test_a_directive_is_read_as_the_whole_pattern_reads_it() -> None:
    assert external.directive("syntax = a b \t") == ("syntax", "a b")
    assert external.directive("a=  \t") == ("a", "\t")  # a value of space only: its last character
    assert external.directive("a=") is None
    assert external.directive("a = x\ny") is None  # `.` takes no newline
    assert external.directive("a= \n") == ("a", " ")
    assert external.directive("=x") is None
    assert external.directive("1a=x") is None


@pytest.mark.parametrize("depth", [20_000, 100_000])
@pytest.mark.parametrize("form", ["run", "document"])
def test_json_nested_too_deep_is_refused_or_passes_but_never_raises(form: str, depth: int) -> None:
    """Review 1 of #1771 at c05e7e14: brackets nested deeper than the JSON parser goes raised `RecursionError` out of
    `check_dockerfile`, which no step catches, so the executor's whole reconcile run stopped. As a `RUN` it is the shell
    form and passes (no cargo build); as the whole document it is no JSON document and has no `FROM`."""
    text = f"FROM rust{PIN}\nRUN " + "[" * depth + "\n" if form == "run" else "[" * depth
    assert external.exec_words("[" * depth) is None
    if form == "run":
        external.check_dockerfile(text.encode())
    else:
        with pytest.raises(Refused, match=external.CONF_INVALID):
            external.check_dockerfile(text.encode())


@pytest.mark.parametrize(
    "run",
    [
        "cargo build --locked --release && strip target/release/server",
        "--mount=type=cache,target=/usr/local/cargo/registry --mount=type=cache,target=/src/target \\\n"
        "    cargo build --locked --release -p server && cp target/release/server /out/",
        "set -eux; \\\n    apt-get update; \\\n    cargo build --locked --release; \\\n"
        "    cp target/release/server /out/",
        "cargo install --locked --root /usr/local server",
        "CARGO_HOME=/c cargo build --locked",
        '["cargo", "build", "--locked", "--release"]',
        "cargo build --locked --release | tee build.log",
        "cargo build --out=build --locked",
        "cargo build --locked --target-dir=/x/cargo-target",  # an option word with cargo in a proven build
        "cargo install --locked cargo-chef",
        'echo "$HOME" > /tmp/x && cargo build --frozen --release',  # quotes and expansions elsewhere are no matter
    ],
)
def test_honest_recipes_pass(run: str) -> None:
    """Locked cargo builds as recipes write them pass every check of the cargo rule."""
    external.check_dockerfile(f"FROM rust{PIN}\nRUN {run}\n".encode())


def test_a_cargo_command_without_a_build_passes() -> None:
    external.check_dockerfile(f"FROM rust{PIN}\nRUN cargo fetch && cargo-build-helper x && echo build\n".encode())


@pytest.mark.parametrize(
    "command",
    [
        # Review 1 of #1771 at 8af9a164: a directory `cargo` and a path part `build` or `b` are no cargo build
        "du -sh /usr/local/cargo/registry target/release/build",
        "rm -rf /usr/local/cargo/registry/cache /usr/local/cargo/git/db target/release/build",
        "rm -rf $CARGO_HOME/registry ~/.cargo/git target/debug/build",
        "cp -r /usr/local/cargo/bin /out/b",
        "cp -r ~/.cargo/registry build",  # a directory `cargo`, then a plain word `build`
        "cargo fetch --manifest-path /src/build/Cargo.toml",  # the program cargo, then a path part `build`
        # Review 2 of #1771: a part of a longer word is no subcommand
        "cargo run --locked --bin migrate -- --out=build",
        "cargo test --no-run --locked --target-dir=build",
        "cargo doc --no-deps --locked --target-dir build.docs",
        "cargo fetch --locked && cargo metadata --format-version=1 --manifest-path=b.toml",
        "apk add --virtual .cargo-deps cargo",  # cargo in a word that is no option
        # Review 1 of #1798, pass 3: an option word whose `cargo` is part of a longer path or name names no cargo
        "tar -xzf x.tgz --directory=/usr/local/cargo/bin",
        "curl -L --output=/tmp/cargo-binstall.tgz https://example.com/x",
        "curl -L --output=/tmp/cargo.tgz https://example.com/x",
        "cp --target-directory=/usr/local/cargo/bin target/release/x",
        "cargo fetch --target-dir=/x/cargo-target",
        "cargo fetch --manifest-path=crates/cargo-x/Cargo.toml",
        # Review 1 of #1798, pass 4: commands that name cargo, quoted or in a path, without a build
        'rm -rf "$HOME/.cargo"',
        'export PATH="$HOME/.cargo/bin:$PATH"',
        '. "$HOME/.cargo/env"',
        "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y && . \"$HOME/.cargo/env\"",
        "echo cargo",
        "apt-get install -y cargo",
        'rm -rf "/usr/local/cargo/registry"',
        'chown -R "$USER" /usr/local/cargo',
        "cp x ~/y && mkdir -p ~/.cargo",  # ~ in commands without cargo (Review 2 of #1806)
    ],
)
def test_paths_through_a_cargo_directory_are_no_cargo_build(command: str) -> None:
    external.check_dockerfile(f"FROM rust{PIN}\nRUN {command}\n".encode())
    with pytest.raises(Refused, match=external.CARGO_UNLOCKED):  # the program cargo by its path still is one
        external.check_dockerfile(f"FROM rust{PIN}\nRUN /usr/local/cargo/bin/cargo build\n".encode())


GLUED_PREFIXES = ("", "env -S", "env -vS", "env --split-string=", "env --split-string ", "su -c", "env -S ", "su -c ")
GLUED_PROGRAMS = ("cargo", "/usr/local/cargo/bin/cargo")
GLUED_SEPARATORS = (
    "\\_", "\\t", "\\n", "\\v", "\\ ", "'", '"', "$", "${IFS}", "`", "*", "?", "[", "]", "{", "}", "(", ")", "!", "<",
    ">", " ",
)  # fmt: skip
GLUED_SUBCOMMANDS = ("build", "b", "install")


def test_every_glued_or_escaped_spelling_of_a_cargo_build_is_refused() -> None:
    """Review 1 of #1798 at 72ce9ee1, closing the family instead of one spelling: cargo - by its name or path, alone, as
    the glued argument of an option (`-S`, `-vS`, `--split-string=`, `-c`) or after it - followed by any character a
    shell or a wrapper may turn into a blank or expand (backslash escapes, quotes, `$`, a backtick, globs, brackets,
    redirections) or a blank, and then `build`, `b` or `install`, is refused in every combination."""
    passed = []
    for prefix in GLUED_PREFIXES:
        for program in GLUED_PROGRAMS:
            for separator in GLUED_SEPARATORS:
                for subcommand in GLUED_SUBCOMMANDS:
                    command = f"{prefix}{program}{separator}{subcommand}"
                    try:
                        external.check_dockerfile(f"FROM rust{PIN}\nRUN {command}\n".encode())
                    except Refused:
                        continue
                    passed.append(command)
    combinations = len(GLUED_PREFIXES) * len(GLUED_PROGRAMS) * len(GLUED_SEPARATORS) * len(GLUED_SUBCOMMANDS)
    assert combinations == 1056
    assert passed == []


@pytest.mark.parametrize(
    "shell",
    [
        '["cargo", "build"]',  # the shell form's text becomes cargo's arguments
        '["/bin/sh", "-c", "cargo build; true"]',  # a script of its own before the text
        '["/bin/sh", "-e"]',  # no `-c` last
        '["/bin/bash", "-o", "-c"]',  # `-o` without `pipefail`
        '["/usr/local/bin/sh", "-c"]',  # not a shell of the system's bin directories
        '["/bin/zsh", "-c"]',
        "/bin/sh -c",  # the shell form, which BuildKit does not take for SHELL
    ],
)
@pytest.mark.parametrize("instruction", ["SHELL", "shell"])
def test_a_shell_that_may_not_run_the_text_as_given_is_no_recipe(instruction: str, shell: str) -> None:
    """Review 2 of #1771: BuildKit runs a shell-form `RUN` as the `SHELL` words followed by its text."""
    with pytest.raises(Refused, match=external.CONF_INVALID):
        external.check_dockerfile(f"FROM rust{PIN}\n{instruction} {shell}\nRUN --release\nRUN x\n".encode())


@pytest.mark.parametrize(
    "shell",
    ['["/bin/bash", "-o", "pipefail", "-c"]', '["/bin/sh", "-c"]', '["/usr/bin/dash", "-eux", "-c"]'],
)
def test_a_posix_shell_with_fixed_options_passes(shell: str) -> None:
    external.check_dockerfile(f"FROM rust{PIN}\nSHELL {shell}\nRUN cargo build --locked --release\n".encode())


@pytest.mark.parametrize(
    "command",
    [
        "cargo build --target-dir ' --locked '",  # a quote
        "cargo build --target-dir x\\ --locked",  # a backslash
        "cargo build < --locked",
        "cargo build --locked --target-dir t*",
        "cargo build --locked --target-dir t?",
        "cargo build --locked --target-dir t[1]",
        "cargo build --locked --target-dir t{a,b}",
        "cargo build --locked --target-dir t(",
        "cargo build --locked --target-dir t)",
        "cargo build --locked --target-dir !x",
        "cargo build --target-dir x\v--locked",  # Python's split takes these for blanks, the shell does not
        "cargo build --target-dir x\f--locked",
        "cargo build --target-dir x\xa0--locked",
        "a-b=c cargo build --locked",  # a word with `=` that is no assignment: another program runs cargo
        "cargo build --locked --target-dir ~",  # `~`, the value of HOME (Review 2 of #1806)
    ],
)
def test_each_character_class_the_contract_excludes_is_refused(command: str) -> None:
    """Review 2 of #1771: one refusal per class `LITERAL_RE` excludes and for a word with `=` that `ASSIGNMENT_RE` does
    not take; each passes when its class is allowed."""
    with pytest.raises(Refused, match=external.CARGO_UNLOCKED):
        external.check_dockerfile(f"FROM rust{PIN}\nRUN {command}\n".encode())
