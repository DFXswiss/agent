"""Nothing a repository contains runs, nothing of the service's environment reaches `git`, and no child outlives its
time; the TLS listener and its renewed certificate."""

from __future__ import annotations

import os
import ssl
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agent_gitmirror import __main__, service
from agent_gitmirror import git as git_module
from agent_gitmirror.git import TOKEN, Git, GitStopped
from agent_gitmirror.settings import PREFIX
from tests.platform.gitmirror.conftest import Start
from tests.platform.gitmirror.kit import REPO, Upstream, environ, objects


def script(path: Path, text: str) -> str:
    path.write_text(f"#!/bin/sh\n{text}\n", "utf-8")
    path.chmod(0o755)
    return str(path)


def test_no_hook_and_no_content_runs(upstream: Upstream, start: Start, tmp_path: Path) -> None:
    """Hooks in the bare repository, and attributes, filters and submodules in the content, stay data."""
    mark = tmp_path / "ran"
    first = upstream.create()
    hostile = {
        ".gitattributes": "* filter=evil diff=evil merge=evil\n",
        ".gitmodules": f'[submodule "x"]\n\tpath = x\n\turl = ext::sh -c "touch {mark}"\n\tupdate = !touch {mark}\n',
        ".gitconfig": f'[filter "evil"]\n\tsmudge = touch {mark}\n',
    }
    bench = start()
    hooks = bench.service.store.path(REPO) / "hooks"
    hooks.mkdir()
    for name in ("reference-transaction", "post-update", "pre-auto-gc", "post-checkout", "update", "proc-receive"):
        script(hooks / name, f"touch {mark}")
    head = upstream.branch("main", hostile, first)
    bench.signal()
    late = upstream.commit(hostile | {"a": "b"}, head)
    assert head in objects(bench.fetch([head]))
    assert late in objects(bench.fetch([late], depth=None))
    assert bench.service.store.maintain(REPO)
    assert not mark.exists()
    assert not (bench.service.store.path(REPO) / "modules").exists()
    assert not list(bench.service.git.home.iterdir())


def test_the_environment_of_a_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GIT_DIR", "GIT_SSH_COMMAND", "GIT_CONFIG_COUNT", "GIT_EXEC_PATH", "https_proxy", "SECRET"):
        monkeypatch.setenv(name, "inherited")
    made = Git(tmp_path / "run", "https", script(tmp_path / "git", 'env; printf "%s\\n" "$@"'))
    lines = made.run(["fetch", "x; touch y"], timeout=30).out.decode().splitlines()
    assert "inherited" not in "".join(lines)
    names = {line.partition("=")[0] for line in lines if line.startswith(("GIT", "HOME"))}
    assert names == {
        "HOME",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_ATTR_NOSYSTEM",
        "GIT_TERMINAL_PROMPT",
        "GIT_NO_LAZY_FETCH",
    }
    assert lines[-2:] == ["fetch", "x; touch y"]
    for item in ("core.hooksPath=/dev/null", "protocol.allow=never", "protocol.https.allow=always"):
        assert lines[lines.index(item) - 1] == "-c"
    assert not any("protocol.file" in line for line in lines)


def test_another_transport_is_refused(upstream: Upstream, tmp_path: Path) -> None:
    upstream.create()
    made = Git(tmp_path / "run", "https")
    done = made.run(["ls-remote", "--end-of-options", f"file://{upstream.path()}"], timeout=30)
    assert "transport 'file' not allowed" in done.reason()


def test_the_token_reaches_git_only_through_askpass(tmp_path: Path) -> None:
    made = Git(tmp_path / "run", "https")
    env = made.environment("the-token")
    assert (env[TOKEN], env["GIT_ASKPASS"]) == ("the-token", str(made.askpass))
    assert "the-token" not in made.askpass.read_text("utf-8")
    asked = Git(tmp_path / "other", "https", str(made.askpass))
    asked.command = [str(made.askpass)]
    assert asked.run(["Username for 'https://x': "], timeout=30, token="the-token").out == b"x-access-token\n"
    assert asked.run(["Password for 'https://x': "], timeout=30, token="the-token").out == b"the-token\n"


def test_a_child_that_outlives_its_time_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also one that ignores `SIGTERM`, with the processes it started."""
    monkeypatch.setattr(git_module, "END_SECONDS", 0.2)
    made = Git(
        tmp_path / "run", "https", script(tmp_path / "git", "trap '' TERM; echo begun; while :; do sleep 0.1; done")
    )
    begun = time.monotonic()
    done = made.run([], timeout=2.0)  # room for a busy machine to start the child before its time ends
    assert (done.code, done.out, done.reason()) == (None, b"begun\n", "time limit")
    with tempfile.TemporaryFile() as empty, made.serving([], empty, 2.0) as process:
        assert process.stdout is not None
        assert process.stdout.read(6) == b"begun\n"
        assert process.stdout.read(1) == b""  # its limit ended it
    assert process.returncode != 0
    assert not made._live
    assert time.monotonic() - begun < 20


def test_the_stop_ends_the_children(tmp_path: Path) -> None:
    made = Git(tmp_path / "run", "https", script(tmp_path / "git", "exec sleep 60"))
    with tempfile.TemporaryFile() as empty, made.serving([], empty, 60) as process:
        made.stop()
        assert process.wait(30) != 0
    with pytest.raises(GitStopped):
        made.run([], timeout=1)


def certificate(directory: Path) -> bytes:
    """A self-signed pair for `localhost`; the certificate."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    directory.mkdir(exist_ok=True)
    (directory / "cert.pem").write_bytes(made)
    encoding, form = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8
    (directory / "key.pem").touch(mode=0o600)
    (directory / "key.pem").write_bytes(key.private_bytes(encoding, form, serialization.NoEncryption()))
    return made


def start_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> str:
    """What the service says when it refuses, with exit code 2, to start with the pair in `tls` of `tmp_path`."""
    upstream = f"file://{tmp_path}"
    for name, value in environ(tmp_path / "root", upstream, TLS_DIR=str(tmp_path / "tls")).items():
        monkeypatch.setenv(name, value)
    assert __main__.main([]) == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("mode", [0o640, 0o620, 0o604, 0o602, 0o644, 0o610])
def test_a_key_others_can_reach_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: int
) -> None:
    certificate(tmp_path / "tls")
    (tmp_path / "tls" / "key.pem").chmod(mode)
    said = start_refused(tmp_path, monkeypatch, capsys)
    assert said == (
        f"agent-gitmirror: {PREFIX}TLS_DIR holds a key.pem that is open to its group or to others"
        " (mode 0600 is needed)\n"
    )


def test_a_key_behind_a_symlink_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    certificate(tmp_path / "tls")
    key = tmp_path / "tls" / "key.pem"
    key.symlink_to(key.rename(tmp_path / "elsewhere.pem"))
    assert f"{PREFIX}TLS_DIR holds a key.pem that is a symlink" in start_refused(tmp_path, monkeypatch, capsys)


def test_a_key_of_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The service's own user is another one than the file's; a key of root is taken, whoever the service runs as."""
    certificate(tmp_path / "tls")
    key = tmp_path / "tls" / "key.pem"
    if os.geteuid() == 0:
        service.check_key(key)
        os.chown(key, 12345, -1)
    else:
        other = os.geteuid() + 1
        monkeypatch.setattr(os, "geteuid", lambda: other)
    assert "owned by neither the service's own user nor root" in start_refused(tmp_path, monkeypatch, capsys)


def test_the_tls_listener(upstream: Upstream, start: Start, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A fetch over TLS, a client without TLS, and a renewed pair that is taken over once it is complete."""
    caplog.set_level("INFO", "agent_gitmirror")
    first = upstream.create()
    directory = tmp_path / "tls"
    trusted = certificate(directory)
    bench = start(TLS_DIR=str(directory))
    with pytest.raises(OSError, match=r"."):
        bench.ask("GET", "/health")
    bench.context = ssl.create_default_context(cadata=trusted.decode())
    assert first in objects(bench.fetch([first]))
    assert bench.fetch([first], signed=None).error == "ticket_missing"
    refresh = bench.service.scheduler.after
    refresh()
    (directory / "cert.pem").write_text("half written", "utf-8")
    refresh()
    assert "the certificate cannot be read" in caplog.text
    assert bench.ask("GET", "/health").status == 200
    renewed = certificate(directory)
    os.utime(directory / "cert.pem", (1, 1))
    (directory / "key.pem").chmod(0o640)
    refresh()
    assert "the renewed certificate is not taken: " in caplog.text
    assert bench.ask("GET", "/health").status == 200  # still with the old pair
    (directory / "key.pem").chmod(0o600)
    refresh()
    assert "the certificate was renewed" in caplog.text
    with pytest.raises(ssl.SSLCertVerificationError):
        bench.ask("GET", "/health")
    bench.context = ssl.create_default_context(cadata=renewed.decode())
    assert bench.ask("GET", "/health").status == 200
