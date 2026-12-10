"""The controller's check of an image archive and its push to a registry (`agent_runner.ci.publish`, ADR-865 section
4) against the registry double with its token service (`agent_doubles.ci.registry`): every answer a registry and a
token service give - `200`/`201`/`202`, the `401` challenge, `403`, `404`, `5xx`, a wrong digest, malformed JSON and a
timeout."""

from __future__ import annotations

import base64
import json
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.ci.registry import TIMEOUT, Registry
from agent_runner.ci import publish
from agent_runner.ci.publish import (
    BUILD,
    DOCKER_MANIFEST,
    OCI_MANIFEST,
    RETAG,
    UNCHANGED,
    ArchiveRefused,
    Blob,
    Image,
    PublishError,
    check_archive,
    read_credential,
)

from .kit import SHA
from .oci import (
    HOST,
    IMAGE,
    TOKEN,
    TOKEN_HOST,
    USERNAME,
    descriptor,
    digest,
    encode,
    facts,
    image_entries,
    publisher,
    registry,
    transport,
    write_tar,
)

TAG = "beta"


def _archive(tmp_path: Path, **changes: Any) -> tuple[Path, Image]:
    path = tmp_path / "image.tar"
    entries, _raw = image_entries(**changes)
    write_tar(path, entries)
    size, sha = facts(path)
    return path, check_archive(path, size=size, sha256=sha)


def _refused(path: Path) -> str:
    size, sha = facts(path)
    with pytest.raises(ArchiveRefused) as refused:
        check_archive(path, size=size, sha256=sha)
    return refused.value.reason


# -- the checks of the archive -------------------------------------------------------------------------------------


def test_a_buildx_archive_passes_its_checks(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    entries, raw = image_entries()
    write_tar(path, entries, trailing=b"\0" * 200_000)  # what follows the end of the tar counts for the file's digest
    size, sha = facts(path)
    image = check_archive(path, size=size, sha256=sha)
    assert (image.manifest, image.media_type, image.digest) == (raw, OCI_MANIFEST, digest(raw))
    config = json.loads(raw)["config"]
    assert image.blobs[0] == Blob(config["digest"], config["size"])  # the configuration first, then the layers
    assert image.blobs[1:] == (Blob(digest(b"layer one"), 9), Blob(digest(b"layer two"), 9))
    with pytest.raises(ArchiveRefused, match="archive_mismatch"):
        check_archive(path, size=size + 1, sha256=sha)
    with pytest.raises(ArchiveRefused, match="archive_mismatch"):
        check_archive(path, size=size, sha256="0" * 64)


def test_an_index_of_one_manifest_is_followed_once(tmp_path: Path) -> None:
    path, image = _archive(tmp_path, nested=True)
    assert image.media_type == OCI_MANIFEST
    entries, _raw = image_entries(nested=True)
    inner = json.loads(dict(entries)["index.json"] or b"")
    twice = {"schemaVersion": 2, "manifests": [descriptor(publish.OCI_INDEX, encode(inner))]}
    entries.append((f"blobs/sha256/{digest(encode(inner))[7:]}", encode(inner)))
    entries = [entry for entry in entries if entry[0] != "index.json"] + [("index.json", encode(twice))]
    write_tar(path, entries)
    assert _refused(path) == "archive_index"  # an index of an index is not followed


@pytest.mark.parametrize(
    "index",
    [
        {"manifests": []},
        {"manifests": "x"},
        {"manifests": ["x"]},
        {"manifests": [{"mediaType": OCI_MANIFEST, "digest": "sha256:xyz", "size": 1}]},
    ],
)
def test_an_index_that_does_not_name_exactly_one_manifest_is_refused(tmp_path: Path, index: dict[str, Any]) -> None:
    path = tmp_path / "image.tar"
    write_tar(path, image_entries(index=index)[0])
    assert _refused(path) == "archive_index"


def test_an_index_of_two_manifests_and_entries_it_does_not_name(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    entries, raw = image_entries()
    two = {"manifests": [descriptor(OCI_MANIFEST, raw), descriptor(OCI_MANIFEST, raw)]}
    write_tar(path, image_entries(index=two)[0])
    assert _refused(path) == "archive_index"
    write_tar(path, [entry for entry in entries if entry[0] != "index.json"])
    assert _refused(path) == "archive_index"  # no index.json
    for text in (b"not json", b"[1]"):
        write_tar(path, [entry for entry in entries if entry[0] != "index.json"] + [("index.json", text)])
        assert _refused(path) == "archive_index"


@pytest.mark.parametrize(
    "extra",
    [
        [("etc/passwd", b"x")],
        [("index.json", b"{}")],  # a name twice
        [("blobs/sha256/short", b"x")],
        [("blobs/other", None)],
        [("oci-layout/x", b"x")],
    ],
)
def test_names_outside_the_layout_are_refused(tmp_path: Path, extra: list[tuple[str, bytes | None]]) -> None:
    path = tmp_path / "image.tar"
    write_tar(path, image_entries()[0] + extra)
    assert _refused(path) == "archive_entry"


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE])
def test_links_and_devices_are_refused(tmp_path: Path, kind: bytes) -> None:
    info = tarfile.TarInfo("blobs/sha256/" + "0" * 64)
    info.type, info.linkname = kind, "/etc/passwd"
    path = tmp_path / "image.tar"
    write_tar(path, image_entries()[0], extra=[info])
    assert _refused(path) == "archive_entry"


def test_a_directory_in_place_of_a_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    write_tar(path, [("index.json", None)])
    assert _refused(path) == "archive_entry"
    write_tar(path, [("blobs", b"x")])
    assert _refused(path) == "archive_entry"
    write_tar(path, [("./blobs/", None), ("./blobs/sha256/", None)])  # `./` and a slash at the end are the same name
    assert _refused(path) == "archive_index"


def test_blobs_must_have_their_digest_and_the_size_the_manifest_names(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    entries, raw = image_entries()
    wrong = [(name, b"changed" if data == b"layer one" else data) for name, data in entries]
    write_tar(path, wrong)
    assert _refused(path) == "archive_blob"
    manifest = json.loads(raw)
    manifest["layers"][0]["size"] = 8
    write_tar(path, image_entries(manifest=manifest)[0])
    assert _refused(path) == "archive_blob"
    manifest["layers"][0] = descriptor("x", b"not in the archive")
    write_tar(path, image_entries(manifest=manifest)[0])
    assert _refused(path) == "archive_blob"
    manifest["layers"][0] = descriptor("x", b"layer one", size=True)
    write_tar(path, image_entries(manifest=manifest)[0])
    assert _refused(path) == "archive_blob"
    with pytest.raises(ArchiveRefused, match="archive_blob"):
        publish._read(path, digest(b"anything"), {digest(b"anything"): 8})  # named but gone since the first pass
    with pytest.raises(ArchiveRefused, match="archive_blob"):
        publish._read(path, digest(b"anything"), {})  # not in the archive


def test_a_manifest_must_be_one(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    entries, raw = image_entries()
    manifest = json.loads(raw)
    for changed in (
        {**manifest, "mediaType": DOCKER_MANIFEST},
        {**manifest, "layers": "x"},
        {key: value for key, value in manifest.items() if key != "config"},
    ):
        write_tar(path, image_entries(manifest=changed)[0])
        assert _refused(path) == "archive_index"
    config = json.loads(dict(entries)["blobs/sha256/" + manifest["config"]["digest"][7:]] or b"")
    index = {"manifests": [{**manifest["config"], "mediaType": "application/vnd.oci.image.config.v1+json"}]}
    write_tar(path, image_entries(index=index)[0])
    assert _refused(path) == "archive_index"  # the index names a configuration, no manifest
    index = {"manifests": [{"digest": digest(raw), "size": len(raw)}]}
    write_tar(path, image_entries(index=index)[0])
    assert _refused(path) == "archive_index"  # no media type
    assert config["architecture"] == "arm64"
    raw_digest = digest(b"[]")
    not_json = [*entries, (f"blobs/sha256/{raw_digest[7:]}", b"[]")]
    index = {"manifests": [{"mediaType": OCI_MANIFEST, "digest": raw_digest, "size": 2}]}
    write_tar(path, [entry for entry in not_json if entry[0] != "index.json"] + [("index.json", encode(index))])
    assert _refused(path) == "archive_index"


def test_the_platform_must_be_linux_arm64(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    write_tar(path, image_entries(architecture="amd64")[0])
    assert _refused(path) == "archive_platform"
    write_tar(path, image_entries(os_name="windows")[0])
    assert _refused(path) == "archive_platform"
    entries, raw = image_entries()
    for platform in ({"os": "linux", "architecture": "amd64"}, "linux/arm64"):
        index = {"manifests": [descriptor(OCI_MANIFEST, raw, platform=platform)]}
        write_tar(path, image_entries(index=index)[0])
        assert _refused(path) == "archive_platform"
    index = {"manifests": [descriptor(OCI_MANIFEST, raw, platform={"os": "linux", "architecture": "arm64"})]}
    write_tar(path, image_entries(index=index)[0])
    size, sha = facts(path)
    assert check_archive(path, size=size, sha256=sha).digest == digest(raw)
    manifest = json.loads(raw)
    manifest["config"] = descriptor("x", b"not json")
    entries = image_entries(manifest=manifest)[0] + [(f"blobs/sha256/{digest(b'not json')[7:]}", b"not json")]
    write_tar(path, entries)
    assert _refused(path) == "archive_platform"


def test_manifests_and_indexes_have_a_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "image.tar"
    write_tar(path, image_entries()[0])
    monkeypatch.setattr(publish, "MANIFEST_MAX", 40)
    assert _refused(path) == "archive_oversized"  # index.json
    monkeypatch.setattr(publish, "MANIFEST_MAX", 200)
    assert _refused(path) == "archive_oversized"  # the manifest


def test_an_archive_that_is_no_tar_or_is_gone_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    path.write_bytes(b"\x01" * 2000)
    assert _refused(path) == "archive_unreadable"
    with pytest.raises(ArchiveRefused, match="archive_unreadable"):
        check_archive(tmp_path / "missing.tar", size=0, sha256="0" * 64)


# -- the registry ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("relative", [False, True])
def test_a_checked_image_is_pushed_under_the_commit_and_then_the_channel_tag(tmp_path: Path, relative: bool) -> None:
    """The upload's `Location` absolute on the registry's host (Docker Hub) or only its path: both are taken."""
    path, image = _archive(tmp_path)
    double = registry()
    double.relative_location = relative
    double.blobs[(IMAGE, image.blobs[1].digest)] = b"layer one"  # the registry has one layer already
    publisher(double).publish(IMAGE, path, image, SHA, TAG)
    assert double.tags[(IMAGE, SHA)] == double.tags[(IMAGE, TAG)] == image.digest
    assert double.manifests[(IMAGE, image.digest)] == (OCI_MANIFEST, image.manifest)
    assert set(double.blobs) == {(IMAGE, blob.digest) for blob in image.blobs}
    writes = [(method, url) for method, _host, url in double.journal if method in ("POST", "PUT")]
    assert sum(method == "POST" for method, _ in writes) == 2  # the layer it had is not uploaded again
    assert writes[-2:] == [("PUT", f"/v2/{IMAGE}/manifests/{SHA}"), ("PUT", f"/v2/{IMAGE}/manifests/{TAG}")]
    confirm = double.journal.index(("HEAD", HOST, f"/v2/{IMAGE}/manifests/{SHA}"))
    assert confirm < double.journal.index(("PUT", HOST, f"/v2/{IMAGE}/manifests/{TAG}"))
    assert double.token_requests == [{"service": [HOST], "scope": [f"repository:{IMAGE}:pull,push"]}]
    assert all(host in (HOST, TOKEN_HOST) for _method, host, _url in double.journal)
    posts = len([entry for entry in double.journal if entry[0] == "POST"])
    double.faults["challenge"] = [(401, {}, {"www-authenticate": f'Bearer realm="https://{TOKEN_HOST}/token"'})]
    publisher(double).publish(IMAGE, path, image, SHA, TAG)  # again: every blob is there; a challenge without service
    assert len([entry for entry in double.journal if entry[0] == "POST"]) == posts
    assert double.token_requests[-1] == {"scope": [f"repository:{IMAGE}:pull,push"]}


def test_the_state_of_a_head_at_the_registry(tmp_path: Path) -> None:
    _path, image = _archive(tmp_path)
    double = registry()
    client = publisher(double)
    assert client.state(IMAGE, SHA, TAG) == BUILD
    for blob in image.blobs:  # what a push of the head left at the registry before a restart
        double.blobs[(IMAGE, blob.digest)] = b""
    double.tag(IMAGE, SHA, OCI_MANIFEST, image.manifest)
    assert client.state(IMAGE, SHA, TAG) == RETAG
    double.tag(IMAGE, TAG, OCI_MANIFEST, b'{"other": 1}')
    assert client.state(IMAGE, SHA, TAG) == RETAG
    client.retag(IMAGE, SHA, TAG)
    assert double.tags[(IMAGE, TAG)] == image.digest
    assert client.state(IMAGE, SHA, TAG) == UNCHANGED
    assert len(double.token_requests) == 1  # the bearer token is kept for the image


def test_a_retag_checks_what_it_reads(tmp_path: Path) -> None:
    _path, image = _archive(tmp_path)
    double = registry()
    with pytest.raises(PublishError, match="state not_found"):
        publisher(double).retag(IMAGE, SHA, TAG)
    double.tag(IMAGE, SHA, OCI_MANIFEST, image.manifest)
    other = digest(b"other")
    double.faults["manifest_get"] = [(200, "{}", {"docker-content-digest": other})]
    with pytest.raises(PublishError, match="state digest"):
        publisher(double).retag(IMAGE, SHA, TAG)
    double.faults["manifest_get"] = [(200, {}, {"content-type": "text/plain", "docker-content-digest": digest(b"{}")})]
    with pytest.raises(PublishError, match="state digest"):
        publisher(double).retag(IMAGE, SHA, TAG)
    double.faults["manifest_put"] = [(500, {})]
    with pytest.raises(PublishError, match="channel server"):
        publisher(double).retag(IMAGE, SHA, TAG)
    assert (IMAGE, TAG) not in double.tags


def test_the_realm_must_be_on_the_configured_token_host(tmp_path: Path) -> None:
    path, image = _archive(tmp_path)
    for token_host in ("auth.elsewhere.test", "registry.test"):
        double = registry()
        with pytest.raises(PublishError, match="blob realm_refused"):
            publisher(double, token_host=token_host).publish(IMAGE, path, image, SHA, TAG)
        assert double.token_requests == []  # nothing was sent to the realm
    for realm in ("http://auth.registry.test/token", "https://auth.registry.test:8443/token"):
        double = registry()
        double.faults["challenge"] = [(401, {}, {"www-authenticate": f'Bearer realm="{realm}"'})]
        with pytest.raises(PublishError, match="blob realm_refused"):
            publisher(double).publish(IMAGE, path, image, SHA, TAG)
    double = registry()
    double.faults["challenge"] = [(401, {}, {"www-authenticate": 'Basic realm="registry"'})]
    with pytest.raises(PublishError, match="blob realm_refused"):
        publisher(double).publish(IMAGE, path, image, SHA, TAG)


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ((401, {"details": "incorrect username or password"}), "unauthorized"),
        ((403, {}), "denied"),
        ((503, {}), "server"),
        ((200, "not json"), "invalid"),
        ((200, [1]), "invalid"),
        ((200, {"token": ""}), "invalid"),
        ((TIMEOUT, ""), "unreachable"),
    ],
)
def test_the_token_service_answers(tmp_path: Path, fault: tuple[Any, ...], reason: str) -> None:
    path, image = _archive(tmp_path)
    double = registry()
    double.faults["token"] = [fault]
    with pytest.raises(PublishError) as failed:
        publisher(double).publish(IMAGE, path, image, SHA, TAG)
    assert (failed.value.call, failed.value.reason) == ("token", reason)
    assert (IMAGE, SHA) not in double.tags


def test_a_token_is_kept_only_while_it_is_valid(tmp_path: Path) -> None:
    double = registry()
    clock = [0.0]
    client = publisher(double, clock=lambda: clock[0])
    client.state(IMAGE, SHA, TAG)
    assert client.tokens[IMAGE][1] == 290.0  # 300 s of the registry, less the margin
    clock[0] = 291.0
    client.state(IMAGE, SHA, TAG)
    assert len(double.token_requests) == 2
    double.faults["token"] = [(200, {"access_token": "opaque", "expires_in": 30})]
    client.tokens.clear()
    with pytest.raises(PublishError, match="state unauthorized"):
        client.state(IMAGE, SHA, TAG)  # the double never issued that token: refused again after the answer
    assert client.tokens[IMAGE] == ("opaque", 291.0 + 20.0)
    double.faults["token"] = [(200, {"token": "opaque", "expires_in": True})]
    client.tokens.clear()
    with pytest.raises(PublishError, match="state unauthorized"):
        client.state(IMAGE, SHA, TAG)
    assert client.tokens[IMAGE] == ("opaque", 291.0 + 50.0)  # no valid lifetime: 60 s


def test_an_account_without_the_image_is_refused(tmp_path: Path) -> None:
    path, image = _archive(tmp_path)
    double = registry("example-org/other")
    with pytest.raises(PublishError, match="blob unauthorized"):
        publisher(double).publish(IMAGE, path, image, SHA, TAG)


@pytest.mark.parametrize(
    ("key", "fault", "call", "reason"),
    [
        ("blob", (500, {}), "blob", "server"),
        ("blob", (403, {}), "blob", "denied"),
        ("blob", (TIMEOUT, ""), "blob", "unreachable"),
        ("upload", (500, {}), "upload", "server"),
        ("upload", (202, {}), "upload", "invalid"),
        ("upload", (202, {}, {"location": "https://elsewhere.test/upload"}), "upload", "invalid"),
        ("upload", (202, {}, {"location": f"http://{HOST}/v2/{IMAGE}/blobs/uploads/abc"}), "upload", "invalid"),
        ("upload", (202, {}, {"location": f"https://{HOST}:8443/v2/{IMAGE}/blobs/uploads/abc"}), "upload", "invalid"),
        ("upload_put", (400, {"errors": [{"code": "DIGEST_INVALID"}]}), "upload", "invalid"),
        ("upload_put", (401, {}), "upload", "unauthorized"),
        ("manifest_put", (500, {}), "manifest", "server"),
        ("manifest_put", (201, {}, {"docker-content-digest": digest(b"other")}), "manifest", "digest"),
        ("manifest_head", (404, {}), "confirm", "digest"),
        ("manifest_head", (200, {}, {"docker-content-digest": digest(b"other")}), "confirm", "digest"),
        ("manifest_head", (200, {}), "confirm", "invalid"),
        ("manifest_head", (502, {}), "confirm", "server"),
    ],
)
def test_a_push_that_fails_leaves_the_channel_tag_where_it_was(
    tmp_path: Path, key: str, fault: tuple[Any, ...], call: str, reason: str
) -> None:
    path, image = _archive(tmp_path)
    double = registry()
    old = double.tag(IMAGE, TAG, OCI_MANIFEST, b'{"older": 1}')
    double.faults[key] = [fault]
    with pytest.raises(PublishError) as failed:
        publisher(double).publish(IMAGE, path, image, SHA, TAG)
    assert (failed.value.call, failed.value.reason) == (call, reason)
    assert double.tags[(IMAGE, TAG)] == old


def test_the_channel_tag_that_fails_after_the_commit_tag(tmp_path: Path) -> None:
    path, image = _archive(tmp_path)
    double = registry()
    double.faults["manifest_put"] = [(201, {}), (503, {})]
    double.faults["manifest_head"] = [(200, {}, {"docker-content-digest": image.digest})]
    with pytest.raises(PublishError, match="channel server"):
        publisher(double).publish(IMAGE, path, image, SHA, TAG)
    assert (IMAGE, TAG) not in double.tags


def test_an_archive_that_changed_after_its_check_is_not_pushed(tmp_path: Path) -> None:
    path, image = _archive(tmp_path)
    missing = Image(image.manifest, image.media_type, image.digest, (*image.blobs, Blob(digest(b"gone"), 4)))
    with pytest.raises(PublishError, match="upload unreadable"):
        publisher(registry()).publish(IMAGE, path, missing, SHA, TAG)
    path.unlink()
    with pytest.raises(PublishError, match="upload unreadable"):
        publisher(registry()).publish(IMAGE, path, image, SHA, TAG)


# -- the token check of `agent-ci registry set` -------------------------------------------------------------------


def _jwt(claims: Any) -> str:
    part = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{part}.c2ln"


def test_the_token_check_asks_for_every_image() -> None:
    double = registry(IMAGE, "example-org/second")
    publisher(double).check_token([IMAGE, "example-org/second"])
    assert double.token_requests[-1]["scope"] == [
        f"repository:{IMAGE}:pull,push",
        "repository:example-org/second:pull,push",
    ]
    with pytest.raises(PublishError, match="token denied"):
        publisher(registry(IMAGE)).check_token([IMAGE, "example-org/second"])
    with pytest.raises(PublishError, match="token unauthorized"):
        publisher(double, credential=lambda: (USERNAME, "wrong")).check_token([IMAGE])


@pytest.mark.parametrize(
    "token",
    ["opaque-token", "a.%%%.c", _jwt([1]), _jwt({"sub": "x"}), "a.bm90IGpzb24.c"],
)
def test_a_token_that_names_no_access_is_taken(token: str) -> None:
    double = registry()
    double.faults["token"] = [(200, {"token": token})]
    publisher(double).check_token([IMAGE])


def test_the_token_check_needs_a_registry_that_asks_for_a_token() -> None:
    double = registry()
    double.faults["v2"] = [(200, {})]
    with pytest.raises(PublishError, match="token invalid"):
        publisher(double).check_token([IMAGE])
    double.faults["v2"] = [(TIMEOUT, "")]
    with pytest.raises(PublishError, match="token unreachable"):
        publisher(double).check_token([IMAGE])
    double.faults["token"] = [(200, {"token": _jwt({"access": [{"type": "repository", "name": IMAGE}]})})]
    with pytest.raises(PublishError, match="token denied"):
        publisher(double).check_token([IMAGE])  # no actions named


def test_the_credential_file(tmp_path: Path) -> None:
    path = tmp_path / "registry.json"
    with pytest.raises(PublishError, match="credential unreadable"):
        read_credential(path)
    for text in ("not json", "[]", '{"username": "x"}', '{"username": "", "token": "t"}'):
        path.write_text(text)
        with pytest.raises(PublishError, match="credential"):
            read_credential(path)
    path.write_text(json.dumps({"username": USERNAME, "token": TOKEN}))
    assert read_credential(path) == (USERNAME, TOKEN)


def test_the_registry_double_answers_what_the_publisher_never_sends() -> None:
    """The double's remaining answers, as a registry gives them (so a change of the publisher cannot rely on more)."""
    double = registry()
    client = httpx.Client(transport=transport(double))
    assert client.get("https://elsewhere.test/v2/").status_code == 404
    assert client.get(f"https://{TOKEN_HOST}/token", headers={"authorization": "Basic /w=="}).status_code == 401
    assert client.get(f"https://{TOKEN_HOST}/token").status_code == 401
    token = client.get(
        f"https://{TOKEN_HOST}/token",
        params={"scope": [f"repository:{IMAGE}:pull", "repository:other/x:pull", "bad"]},
        auth=(USERNAME, TOKEN),
    ).json()["token"]
    bearer = {"authorization": f"Bearer {token}"}
    assert client.get(f"https://{HOST}/v2/", headers=bearer).status_code == 200
    assert client.put(f"https://{HOST}/v2/{IMAGE}/manifests/x", headers=bearer).status_code == 401  # pull only
    push = client.get(
        f"https://{TOKEN_HOST}/token", params={"scope": f"repository:{IMAGE}:pull,push"}, auth=(USERNAME, TOKEN)
    ).json()["token"]
    bearer = {"authorization": f"Bearer {push}"}
    assert client.get(f"https://{HOST}/v2/{IMAGE}/blobs/uploads/", headers=bearer).status_code == 404
    assert client.put(f"https://{HOST}/v2/{IMAGE}/blobs/uploads/abc", headers=bearer).status_code == 404
    location = client.post(f"https://{HOST}/v2/{IMAGE}/blobs/uploads/", headers=bearer).headers["location"]
    assert location.startswith(f"https://{HOST}/v2/{IMAGE}/blobs/uploads/")  # absolute, as Docker Hub answers
    wrong = client.put(f"{location}&digest={digest(b'other')}", headers=bearer, content=b"blob")
    assert wrong.status_code == 400  # DIGEST_INVALID
    answer = client.put(f"https://{HOST}/v2/{IMAGE}/manifests/x", headers={**bearer, "content-type": "text/plain"})
    assert answer.status_code == 415
    body = encode({"config": descriptor("x", b"unknown"), "layers": []})
    answer = client.put(
        f"https://{HOST}/v2/{IMAGE}/manifests/x", headers={**bearer, "content-type": OCI_MANIFEST}, content=body
    )
    assert answer.status_code == 400
    assert client.get(f"https://{HOST}/v2/{IMAGE}/manifests/{digest(b'x')}", headers=bearer).status_code == 404
    assert isinstance(double, Registry)
