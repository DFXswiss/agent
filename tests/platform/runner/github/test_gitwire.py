"""U-RUN-github: Git's wire format of `github.bundle` (HOT-58): the fetch request, the bundle header and the untrusted
reading of a fetch answer - framing, side bands, refusals and the pack's header and checksum - against packs of the
GitHub double, and the real `git` reading a bundle made from them."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import EXEC_MODE, FILE_MODE, Commit, ObjectStore, Signature
from agent_runner.github import gitwire

SHA = "0123456789abcdef0123456789abcdef01234567"


def store() -> tuple[ObjectStore, str, str]:
    objects = ObjectStore()
    who = Signature("Octo", "octo@example.com", 1_800_000_000)
    first = objects.build({"README.md": (FILE_MODE, objects.put_blob(b"hello\n"))})
    base = objects.put_commit(Commit(first, (), who, who, "First.\n"))
    files = {
        "README.md": (FILE_MODE, objects.put_blob(b"hello\n")),
        "run.sh": (EXEC_MODE, objects.put_blob(b"echo run\n")),
        "big.bin": (FILE_MODE, objects.put_blob(bytes(range(256)) * 600)),
    }
    head = objects.put_commit(Commit(objects.build(files), (base,), who, who, "Second.\n"))
    return objects, base, head


def read(raw: bytes, pieces: int = 7) -> tuple[bytes, gitwire.Answer]:
    out = bytearray()
    answer = gitwire.Answer(out.extend)
    for start in range(0, len(raw), pieces):
        answer.feed(raw[start : start + pieces])
    answer.close()
    return bytes(out), answer


def valid_pack() -> bytes:
    objects, _base, head = store()
    return gitpack.pack(objects, [head])


def test_the_fetch_request_wants_each_commit_once_and_is_done() -> None:
    body = gitwire.fetch_request([SHA, SHA, "f" * 40])
    assert gitpack.parse_fetch(body) == [SHA, "f" * 40]
    assert body.startswith(b"0012command=fetch\n0017object-format=sha1\n0001")
    assert body.endswith(b"0009done\n0000")
    for bad in ([], ["F" * 40], [SHA[:7]]):
        with pytest.raises(ValueError, match="full lower-case SHAs"):
            gitwire.fetch_request(bad)


def test_the_fetch_request_of_a_sha256_repository_names_its_format() -> None:
    wanted = "c" * 64
    body = gitwire.fetch_request([wanted])
    assert gitpack.parse_fetch(body) == [wanted]
    assert gitpack.requested_format(body) == "sha256"
    assert gitpack.requested_format(gitwire.fetch_request([SHA])) == "sha1"
    assert body.startswith(b"0012command=fetch\n0019object-format=sha256\n0001")
    with pytest.raises(ValueError, match="one object format"):
        gitwire.fetch_request([SHA, wanted])
    for bad in (["c" * 63], ["C" * 64], ["c" * 41]):
        with pytest.raises(ValueError, match="full lower-case SHAs"):
            gitwire.fetch_request(bad)


def test_the_bundle_header_of_a_sha256_repository_is_v3_with_its_format() -> None:
    head = "c" * 64
    header = gitwire.bundle_header([(head, "refs/heads/head"), (head, "HEAD")])
    assert header == f"# v3 git bundle\n@object-format=sha256\n{head} refs/heads/head\n{head} HEAD\n\n".encode()
    with pytest.raises(ValueError, match="bundle refs of more than one object format"):
        gitwire.bundle_header([(head, "refs/heads/head"), (SHA, "HEAD")])


def test_the_pack_of_a_sha256_repository_ends_with_its_sha256() -> None:
    objects = ObjectStore("sha256")
    who = Signature("Octo", "octo@example.com", 1_800_000_000)
    tree = objects.build({"a.txt": (FILE_MODE, objects.put_blob(b"a\n"))})
    head = objects.put_commit(Commit(tree, (), who, who, "First.\n"))
    data = gitpack.pack(objects, [head])
    assert data[-32:] == hashlib.sha256(data[:-32]).digest()
    out = bytearray()
    reader = gitwire.Answer(out.extend, "sha256")
    reader.feed(gitpack.answer(data))
    reader.close()
    assert bytes(out) == data
    sha1 = gitwire.Answer(bytearray().extend)  # read as SHA-1, the trailer of a SHA-256 pack does not match
    sha1.feed(gitpack.answer(data))
    with pytest.raises(gitwire.WireInvalid):
        sha1.close()


def test_the_bundle_header_names_its_refs() -> None:
    header = gitwire.bundle_header([(SHA, "refs/heads/head"), (SHA, "HEAD")])
    assert header == f"# v2 git bundle\n{SHA} refs/heads/head\n{SHA} HEAD\n\n".encode()
    for refs in ([], [("x" * 40, "HEAD")], [(SHA, "refs/tags/v1")], [(SHA, "refs/heads/a b")]):
        with pytest.raises(ValueError, match="bundle"):
            gitwire.bundle_header(refs)


def test_an_answer_of_the_double_is_read_whole_in_any_pieces() -> None:
    objects, base, head = store()
    data = gitpack.pack(objects, [head])
    raw = gitwire.pkt(b"acknowledgments\n") + gitwire.pkt(b"ready\n") + b"0001" + gitpack.answer(data)
    for pieces in (1, 7, 65536):
        out, answer = read(raw, pieces)
        assert out == data
        assert answer.pack.objects == 7  # two commits, two trees, three blobs (README.md once)
        assert answer.pack.size == len(data)
    tree = objects.commit(base).tree
    readme = objects.files(tree)["README.md"].sha
    assert gitpack.reachable(objects, [base]) == [(base, "commit"), (tree, "tree"), (readme, "blob")]


def test_a_pack_larger_than_one_packet_is_read_across_its_packets() -> None:
    """A pack that does not compress below the size of a pkt-line comes in several packets of the pack band: the
    header is checked once, every later packet goes on to the checksum unchanged."""
    objects = ObjectStore()
    who = Signature("Octo", "octo@example.com", 1_800_000_000)
    noise = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(8000))
    tree = objects.build({"noise.bin": (FILE_MODE, objects.put_blob(noise))})
    head = objects.put_commit(Commit(tree, (), who, who, "Noise.\n"))
    data = gitpack.pack(objects, [head])
    assert len(data) > 2 * 65515
    raw = gitpack.answer(data)
    out, answer = read(raw, len(raw))
    assert (out, answer.pack.objects, answer.pack.size) == (data, 3, len(data))


def test_many_tiny_packets_in_one_piece_are_read_in_linear_time() -> None:
    data = valid_pack()
    progress = gitwire.pkt(b"\x02.") * 200_000
    raw = gitwire.pkt(b"packfile\n") + progress + gitpack.answer(data)[len(gitwire.pkt(b"packfile\n")) :]
    out, _answer = read(raw, len(raw))
    assert out == data


def test_progress_and_section_lines_are_skipped() -> None:
    data = valid_pack()
    raw = (
        gitwire.pkt(b"shallow-info\n")
        + gitwire.pkt(b"shallow " + SHA.encode() + b"\n")
        + b"0001"
        + gitwire.pkt(b"packfile\n")
        + gitwire.pkt(b"\x02Counting objects\n")
        + gitpack.answer(data)[len(gitwire.pkt(b"packfile\n")) :]
    )
    out, _answer = read(raw)
    assert out == data


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (gitwire.pkt(b"ERR upload-pack: not our ref " + SHA.encode() + b"\n"), f"upload-pack: not our ref {SHA}"),
        (gitwire.pkt(b"packfile\n") + gitwire.pkt(b"\x03fatal\x00 \xff thing\n"), "fatal? ? thing"),
        (gitwire.pkt(b"ERR \n"), "refused"),
    ],
)
def test_a_refusal_of_the_server_is_fetch_refused(raw: bytes, message: str) -> None:
    with pytest.raises(gitwire.FetchRefused) as caught:
        gitwire.Answer(lambda _data: None).feed(raw)
    assert caught.value.message == message


@pytest.mark.parametrize(
    "raw",
    [
        b"zzzz",  # a length that is no hex
        b"00A0",  # upper-case hex
        b"0003",  # shorter than its own length field
        b"fff1" + b"x" * 65517,  # longer than a pkt-line may be
        gitwire.pkt(b"hello\n"),  # a line before the pack that is no section
        b"0001",  # a delimiter outside a section
        b"0002",  # a response-end packet
        gitwire.pkt(b"packfile\n") + gitwire.pkt(b"\x07x"),  # an unknown band
        gitwire.pkt(b"packfile\n") + b"0000" + b"0000",  # data after the end
        gitwire.pkt(b"packfile\n") + b"0000" + gitwire.pkt(b"x"),  # a line after the end
        gitwire.pkt(b"packfile\n") + gitwire.pkt(b"\x01NOPE" + bytes(8)),  # no pack
        gitwire.pkt(b"packfile\n") + gitwire.pkt(b"\x01PACK" + (4).to_bytes(4, "big") + bytes(4)),  # version 4
    ],
)
def test_a_malformed_answer_is_wire_invalid(raw: bytes) -> None:
    answer = gitwire.Answer(lambda _data: None)
    with pytest.raises(gitwire.WireInvalid):
        answer.feed(raw)


@pytest.mark.parametrize(
    "raw",
    [
        b"",  # nothing at all
        gitwire.pkt(b"packfile\n"),  # no flush
        gitwire.pkt(b"packfile\n") + b"00",  # a cut length
        gitwire.pkt(b"packfile\n") + b"0000",  # no pack data
        gitwire.pkt(b"packfile\n") + gitwire.pkt(b"\x01PACK\x00\x00") + b"0000",  # a cut header
        gitpack.answer(valid_pack()[:-1]),  # a cut trailer
        gitpack.answer(valid_pack()[:-20] + bytes(20)),  # a wrong checksum
    ],
)
def test_an_answer_that_ends_early_or_fails_its_checksum_is_wire_invalid(raw: bytes) -> None:
    answer = gitwire.Answer(lambda _data: None)
    answer.feed(raw)
    with pytest.raises(gitwire.WireInvalid):
        answer.close()


def test_the_double_refuses_requests_it_does_not_serve() -> None:
    for body in (b"zzzz", b"0010", b"0000", gitwire.pkt(b"command=ls-refs\n") + b"0000"):
        with pytest.raises(gitpack.FetchError):
            gitpack.parse_fetch(body)
    without_done = gitwire.fetch_request([SHA]).replace(b"0009done\n", b"")
    with pytest.raises(gitpack.FetchError, match="want and done"):
        gitpack.parse_fetch(without_done)
    assert gitpack.error("upload-pack: not our ref x") == b"0023ERR upload-pack: not our ref x\n"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_git_clones_a_bundle_with_both_commits_and_the_file_modes(tmp_path: Path) -> None:
    objects, base, head = store()
    bundle = tmp_path / "x.bundle"
    with bundle.open("wb") as out:
        out.write(gitwire.bundle_header([(head, "refs/heads/head"), (base, "refs/heads/base"), (head, "HEAD")]))
        reader = gitwire.Answer(out.write)
        reader.feed(gitpack.answer(gitpack.pack(objects, [head, base])))
        reader.close()
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bundle), str(clone)], check=True)
    found = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "HEAD", f"{base}^{{commit}}"], check=True, capture_output=True
    )
    assert found.stdout.decode().split() == [head, base]
    status = subprocess.run(
        ["git", "-C", str(clone), "status", "--porcelain", "--untracked-files=all"], check=True, capture_output=True
    )
    assert status.stdout == b""
    assert (clone / "run.sh").stat().st_mode & 0o100
    assert not (clone / "README.md").stat().st_mode & 0o100
    subprocess.run(["git", "-C", str(clone), "fsck", "--strict", "--no-progress"], check=True)
