"""The settings of the Git mirror: every default, every bound, and the exit code of the entry point."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from agent_gitmirror import __main__, __version__
from agent_gitmirror.settings import PREFIX, App, SettingsError, load
from tests.platform.gitmirror.kit import HUB_KEY, REPO, environ

UPSTREAM = "https://git.example.com"
APP = {"GITHUB_APP_ID": "12", "GITHUB_APP_INSTALLATION_ID": "34", "GITHUB_APP_KEY_SOCKET": "/run/key.sock"}


def test_the_defaults(tmp_path: Path) -> None:
    repos = "Acme/Widgets, acme/b,acme/widgets"
    named = {"HUB_KEY": HUB_KEY.hex(), "ROOT": str(tmp_path), "REPOS": repos, "TLS_DIR": ""}
    found = load({PREFIX + name: value for name, value in named.items()} | {"HOME": "/x"})
    assert (found.hub_key, found.root, found.repos) == (HUB_KEY, tmp_path, ("acme/b", "acme/widgets"))
    assert found.configured == ("acme/b", "Acme/Widgets")  # the first spelling, for GitHub
    assert (found.listen, found.metrics_listen) == (("127.0.0.1", 8095), ("127.0.0.1", 9478))
    assert (found.upstream, found.transport) == ("https://github.com", "https")
    assert (found.reconcile_seconds, found.miss_fetch_seconds, found.max_serves) == (300, 10, 16)
    assert (found.maintenance_hour, found.keep_days, found.tls_dir, found.app) == (3, 14, None, None)


def test_the_repositories_of_a_file(tmp_path: Path) -> None:
    file = tmp_path / "repos"
    file.write_text("# covered\nAcme/One  # the first\n\nacme/two.x\n", "utf-8")
    assert load(environ(tmp_path, UPSTREAM, REPOS_FILE=str(file))).repos == ("acme/one", "acme/two.x", REPO)
    assert load(environ(tmp_path, UPSTREAM, REPOS="", REPOS_FILE=str(file))).repos == ("acme/one", "acme/two.x")


def test_the_app(tmp_path: Path) -> None:
    found = load(environ(tmp_path, UPSTREAM, **APP))
    assert found.app == App(12, 34, Path("/run/key.sock"), "https://api.github.com")


@pytest.mark.parametrize(
    "address", ["https://git.example.com/x/", "http://127.0.0.1:81", "http://localhost", "file:///srv/x"]
)
def test_the_upstream(tmp_path: Path, address: str) -> None:
    found = load(environ(tmp_path, address))
    assert found.upstream == address.rstrip("/")
    assert found.transport == address.partition(":")[0]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HUB_KEY", ""),
        ("HUB_KEY", "ab" * 31),
        ("HUB_KEY", "zz" * 32),
        ("ROOT", ""),
        ("ROOT", "relative"),
        ("ROOT", "/srv/../etc"),
        ("REPOS", ""),
        ("REPOS", "widgets"),
        ("REPOS", "acme/../x"),
        ("REPOS", "acme/."),
        ("REPOS", "-acme/x"),
        ("REPOS", "acme/x.git"),
        ("REPOS_FILE", "/nowhere/at/all"),
        ("LISTEN", "8095"),
        ("LISTEN", "127.0.0.1:70000"),
        ("METRICS_LISTEN", "[::1]:1"),
        ("UPSTREAM", "http://git.example.com"),
        ("UPSTREAM", "ssh://git.example.com"),
        ("UPSTREAM", "https://user@git.example.com"),
        ("UPSTREAM", "https://git.example.com/?x"),
        ("UPSTREAM", "https://[broken"),
        ("UPSTREAM", "file://host/srv"),
        ("RECONCILE_SECONDS", "29"),
        ("RECONCILE_SECONDS", "3601"),
        ("MISS_FETCH_SECONDS", "0"),
        ("MISS_FETCH_SECONDS", "ten"),
        ("MAX_SERVES", "0"),
        ("MAINTENANCE_HOUR", "24"),
        ("KEEP_DAYS", "-1"),
        ("GITHUB_APP_ID", "12"),
        ("GITHUB_API", "https://api.example.com"),
        ("GITHUB_APP_KEY", "secret-value"),
        ("COLOUR", "secret-value"),
    ],
)
def test_a_bad_setting_is_named_without_its_value(tmp_path: Path, name: str, value: str) -> None:
    with pytest.raises(SettingsError) as refused:
        load(environ(tmp_path, UPSTREAM) | {PREFIX + name: value})
    assert PREFIX + name in str(refused.value)
    assert len(value) < 3 or value not in str(refused.value).replace(PREFIX + name, "")


@pytest.mark.parametrize(
    ("name", "value"),
    [("GITHUB_APP_ID", "0"), ("GITHUB_APP_KEY_SOCKET", "key.sock"), ("GITHUB_API", "file:///srv")],
)
def test_a_bad_setting_of_the_app(tmp_path: Path, name: str, value: str) -> None:
    with pytest.raises(SettingsError, match=PREFIX + name):
        load(environ(tmp_path, UPSTREAM, **(APP | {name: value})))


def test_the_entry_point_refuses_with_exit_code_2(tmp_path: Path) -> None:
    named = {"PYTHONPATH": os.pathsep.join(sys.path)}
    given = os.environ | named | environ(tmp_path, UPSTREAM, COLOUR="secret-value")
    done = subprocess.run(
        [sys.executable, "-m", "agent_gitmirror"], env=given, capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 2
    assert done.stderr == f"agent-gitmirror: unknown setting {PREFIX}COLOUR\n"


def test_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        __main__.main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out == f"agent-gitmirror {__version__}\n"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ROOT", "{file}"),
        ("TLS_DIR", "{directory}"),
        ("LISTEN", "192.0.2.1:1"),
        ("METRICS_LISTEN", "192.0.2.1:1"),
    ],
)
def test_a_start_that_a_setting_makes_impossible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, value: str
) -> None:
    (tmp_path / "file").write_text("", "utf-8")
    given = value.format(file=tmp_path / "file", directory=tmp_path)
    for key, text in environ(tmp_path / "root", f"file://{tmp_path}", **{name: given}).items():
        monkeypatch.setenv(key, text)
    assert __main__.main([]) == 2
    assert PREFIX + name in capsys.readouterr().err


def test_the_process_runs_until_sigterm(tmp_path: Path) -> None:
    """The whole process: it starts, holds its data directory against a second one, and ends with exit code 0."""
    named = {"PYTHONPATH": os.pathsep.join(sys.path)}
    given = os.environ | named | environ(tmp_path / "root", f"file://{tmp_path}/none")
    command = [sys.executable, "-m", "agent_gitmirror"]
    with subprocess.Popen(command, env=given, stderr=subprocess.PIPE, text=True) as first:
        try:
            assert first.stderr is not None
            assert any("started repos=1" in line for line in first.stderr)
            second = subprocess.run(command, env=given, capture_output=True, text=True, check=False, timeout=60)
            assert (second.returncode, f"{PREFIX}ROOT" in second.stderr) == (2, True)
            first.send_signal(signal.SIGTERM)
            assert "stopped" in first.stderr.read()
            assert first.wait(30) == 0
        finally:
            first.kill()
