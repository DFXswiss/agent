"""`agent-ci install` and `agent-ci registry set` after the image builds moved to the central executor (ADR-538
section 4c point 8, rule E-78): the options `build=` and `build_cpus=` and the command `registry set` are refused with
`build_rule_central`, a configuration that still names build rules starts with the warning `ci.build_rules_ignored`,
and `uninstall --purge` still removes a registry token an earlier version wrote (the strip check of the runbook)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runner.ci import install
from agent_runner.ci.controller import main
from agent_runner.ci.install import BUILD_RULE_CENTRAL, BUILD_RULE_HINT, InstallFailed, repository_option

from .kit import write_config
from .test_install import AREA, BASE, CONFIG, RECORD_DIR, REPOSITORY, FakeHost, _install, _uninstall

REGISTRY = "registry-1.docker.io"
TOKEN_FILE = BASE / "registry" / f"{REGISTRY}.json"


@pytest.mark.parametrize(
    "option",
    [
        ",build=develop>example-org/example-api:beta",
        ",build=develop>example-org/example-api:beta,build_cpus=8",
        ",build_cpus=8",
        ",build=main>example-org/example-api:latest",
        ", build =x",
    ],
)
def test_build_options_are_refused_as_central(option: str) -> None:
    with pytest.raises(InstallFailed) as refused:
        repository_option(REPOSITORY + option)
    assert (refused.value.code, refused.value.detail) == (BUILD_RULE_CENTRAL, BUILD_RULE_HINT)
    entry = repository_option(REPOSITORY)
    assert not {"builds", "build_cpus"} & set(entry)


def test_the_command_line_refuses_a_build_option(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--config", str(CONFIG), "install", "--repository", REPOSITORY + ",build=develop>example-org/x:beta"]
    assert main(argv, host=FakeHost()) == 2
    assert f"agent-ci install failed: {BUILD_RULE_CENTRAL}" in capsys.readouterr().out


def test_registry_set_is_refused_as_central(capsys: pytest.CaptureFixture[str]) -> None:
    host = FakeHost()
    read: list[str] = []

    def reader() -> str:
        read.append("read")
        return "token"

    argv = ["--config", str(CONFIG), "registry", "set", "--host", REGISTRY, "--username", "example-org"]
    assert main(argv, host=host, read=reader) == 1
    assert capsys.readouterr().out == f"agent-ci registry set refused: {BUILD_RULE_CENTRAL} ({BUILD_RULE_HINT})\n"
    assert read == []  # standard input is never read: no token reaches this device
    assert main(["--config", str(CONFIG), "registry", "set"], host=host) == 1
    assert TOKEN_FILE not in host.files


def test_a_configuration_with_build_rules_starts_with_the_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rules = [{"branch": "develop", "image": "example-org/example-api", "tag": "beta"}]
    path = write_config(tmp_path / "ci.json", app={"key_file": "/nonexistent/app.pem"})
    data = json.loads(path.read_text(encoding="utf-8"))
    data["repositories"][0].update({"builds": rules, "build_cpus": 8, "size": "large"})
    data["registries"] = {REGISTRY: {"credential_file": str(TOKEN_FILE)}}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["--config", str(path)]) == 2  # not set up: it stops after the warnings
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("agent-ci: warning: configuration /repositories/0/size ignored")
    assert lines[1] == f"ci.build_rules_ignored ({BUILD_RULE_HINT})"
    plain = write_config(tmp_path / "plain.json", app={"key_file": "/nonexistent/app.pem"})
    assert main(["--config", str(plain)]) == 2
    assert "ci.build_rules_ignored" not in capsys.readouterr().out


def _earlier_registry(host: FakeHost) -> None:
    """What an earlier version's install created: the directory of the registry tokens, named in the record."""
    host.dirs[BASE / "registry"] = (0o700, 601, 601)
    record = host.json(RECORD_DIR / "install.json")
    record["dirs"].append(str(BASE / "registry"))
    host.files[RECORD_DIR / "install.json"] = (json.dumps(record).encode(), 0o600, 0, 0)


def test_install_creates_no_registry_directory() -> None:
    host = FakeHost()
    assert _install(host)[0] == 0
    assert BASE / "registry" not in host.dirs


def test_uninstall_purge_still_removes_a_token_an_earlier_version_wrote() -> None:
    host = FakeHost()
    assert _install(host)[0] == 0
    _earlier_registry(host)
    data = host.json(CONFIG)
    data["registries"] = {REGISTRY: {"credential_file": str(TOKEN_FILE), "token_host": "auth.docker.io"}}
    host.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    host.files[TOKEN_FILE] = (b'{"username": "u", "token": "t"}', 0o600, 601, 601)
    code, lines = _uninstall(host)
    assert code == 0
    assert f"kept {BASE / 'registry'} (not empty)" in lines  # without --purge the token stays
    assert TOKEN_FILE in host.files
    host = FakeHost()
    assert _install(host)[0] == 0
    _earlier_registry(host)
    host.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    host.files[TOKEN_FILE] = (b"{}", 0o600, 601, 601)
    assert _uninstall(host, purge=True)[0] == 0
    assert TOKEN_FILE not in host.files
    assert not host.exists(BASE / "registry")
    assert not host.exists(BASE / "images")


def test_the_area_keeps_what_it_had_before_install() -> None:
    host = FakeHost()
    before = {"socket": "/old.sock", "images": "/old/images", "merge_gate": []}
    host.files[AREA] = (json.dumps(before).encode(), 0o640, 600, 20)
    assert _install(host)[0] == 0
    assert host.json(AREA)["images"] == str(BASE / "images")
    assert _uninstall(host)[0] == 0
    assert host.json(AREA) == before


@pytest.mark.parametrize(
    "config",
    [
        None,
        b"not json",
        b'{"registries": "x"}',
        json.dumps({"registries": {REGISTRY: {"credential_file": "/etc/passwd"}, "x.test": "y"}}).encode(),
        json.dumps({"registries": {REGISTRY: {"credential_file": str(BASE / "registry" / ".." / "app.pem")}}}).encode(),
    ],
)
def test_purge_removes_only_tokens_in_the_registry_directory(config: bytes | None) -> None:
    host = FakeHost()
    if config is not None:
        host.files[CONFIG] = (config, 0o600, 601, 601)
    assert install._registry_files(host, CONFIG, BASE) == []
