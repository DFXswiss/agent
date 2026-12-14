"""`agent-ci install` with build rules and `agent-ci registry set` (`agent_runner.ci.install`, ADR-865): the option
`build=`, the directories `images/` and `registry/`, the registry entry of the configuration, the uninstall that
removes them again, and the registry token read from standard input, checked at the token service (the registry
double) and written for the controller's account only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.ci.registry import Registry
from agent_runner.ci import install
from agent_runner.ci.controller import main
from agent_runner.ci.install import InstallFailed, configuration, plan_uninstall, registry_set, repository_option
from agent_runner.ci.repos import REGISTRY, parse

from .oci import transport
from .test_install import AREA, BASE, CONFIG, RECORD_DIR, REPOSITORY, FakeHost, _install, _options, _uninstall

BUILDS = (
    REPOSITORY + ",build=develop>example-org/example-api:beta,build=staging>example-org/example-api:stg,build_cpus=8"
)
TOKEN_FILE = BASE / "registry" / f"{REGISTRY}.json"
USERNAME = "example-org"
TOKEN = "dckr_oat_example"


def test_build_rules_as_options() -> None:
    entry = repository_option(BUILDS)
    assert entry["builds"] == [
        {"branch": "develop", "image": "example-org/example-api", "tag": "beta"},
        {"branch": "staging", "image": "example-org/example-api", "tag": "stg"},
    ]
    assert entry["build_cpus"] == 8
    assert "builds" not in repository_option(REPOSITORY)
    for bad in (
        REPOSITORY + ",build=develop",
        REPOSITORY + ",build=develop>example-org/example-api",
        REPOSITORY + ",build=develop>Example/Api:beta",
        REPOSITORY + ",build=develop>example-org/example-api:" + "a" * 40,
        REPOSITORY + ",build=develop>example-org/x:beta,build=develop>example-org/y:beta",
    ):
        with pytest.raises(InstallFailed, match="repository_invalid"):
            repository_option(bad)
    for branch in ("main", "master", "refs/heads/main", "heads/MASTER", "HEAD"):
        with pytest.raises(InstallFailed, match="build_branch_production"):
            repository_option(REPOSITORY + f",build={branch}>example-org/example-api:prod")


def test_install_with_build_rules_names_the_registry_and_uninstall_removes_its_token() -> None:
    host = FakeHost()
    assert _install(host, repositories=(repository_option(BUILDS),))[0] == 0
    config = parse(host.json(CONFIG))
    assert [build.tag for build in config.repositories[0].builds] == ["beta", "stg"]
    registry = config.registries[REGISTRY]
    assert (registry.credential_file, registry.token_host) == (TOKEN_FILE, "auth.docker.io")
    host.files[TOKEN_FILE] = (b'{"username": "u", "token": "t"}', 0o600, 601, 601)
    code, lines = _uninstall(host)
    assert code == 0
    assert f"kept {BASE / 'registry'} (not empty)" in lines  # without --purge the token stays
    assert TOKEN_FILE in host.files
    host = FakeHost()
    assert _install(host, repositories=(repository_option(BUILDS),))[0] == 0
    host.files[TOKEN_FILE] = (b"{}", 0o600, 601, 601)
    assert _uninstall(host, purge=True)[0] == 0
    assert TOKEN_FILE not in host.files
    assert not host.exists(BASE / "registry")
    assert not host.exists(BASE / "images")


def test_an_existing_registry_entry_stays() -> None:
    own = {REGISTRY: {"credential_file": str(BASE / "registry" / "own.json")}}
    data = configuration({"registries": own}, _options(repositories=(repository_option(BUILDS),)))
    assert data["registries"] == own
    data = configuration({"registries": "x"}, _options(repositories=(repository_option(BUILDS),)))
    assert data["registries"][REGISTRY]["token_host"] == "auth.docker.io"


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


def _installed() -> FakeHost:
    host = FakeHost()
    assert _install(host, repositories=(repository_option(BUILDS),))[0] == 0
    return host


def _double() -> Registry:
    double = Registry(host=REGISTRY, token_host="auth.docker.io", service="registry.docker.io")
    double.accounts[(USERNAME, TOKEN)] = {"example-org/example-api"}
    return double


def _set(host: FakeHost, double: Registry, token: str = TOKEN + "\n", **changes: Any) -> tuple[int, list[str]]:
    lines: list[str] = []
    values: dict[str, Any] = {"system": host, "transport": transport(double), "record_dir": RECORD_DIR}
    values.update(changes)
    code = registry_set(
        CONFIG,
        values.pop("registry_host", REGISTRY),
        values.pop("username", USERNAME),
        lines.append,
        lambda: token,
        **values,
    )
    return code, lines


def test_registry_set_checks_the_token_and_writes_it_for_the_controller_only() -> None:
    host, double = _installed(), _double()
    code, lines = _set(host, double)
    assert (code, lines) == (0, [f"agent-ci registry set: done (1 image(s) checked, {TOKEN_FILE})"])
    data, mode, uid, gid = host.files[TOKEN_FILE]
    assert json.loads(data) == {"username": USERNAME, "token": TOKEN}
    assert (mode, uid, gid) == (0o600, 601, 601)
    assert host.dirs[BASE / "registry"] == (0o700, 601, 601)
    assert double.token_requests[-1]["scope"] == ["repository:example-org/example-api:pull,push"]
    assert not any(TOKEN in line for line in lines)


def test_registry_set_refuses_before_anything_is_sent_or_written() -> None:
    double = _double()
    host = _installed()
    assert _set(host, double, username="bad name")[1] == [
        "agent-ci registry set failed: username_invalid letters, digits, ., _, @ and -"
    ]
    assert _set(host, double, token="")[1][0].startswith("agent-ci registry set failed: token_missing")
    assert _set(host, double, token="two words")[1][0].startswith("agent-ci registry set failed: token_missing")
    assert _set(host, double, registry_host="ghcr.io")[1] == ["agent-ci registry set failed: registry_unknown ghcr.io"]
    assert _set(host, double, record_dir=Path("/var/db/none"))[1][0].startswith(
        "agent-ci registry set failed: nothing_installed"
    )
    assert double.token_requests == []
    assert TOKEN_FILE not in host.files
    for text in (None, b"not json", b"{}"):
        broken = _installed()
        if text is None:
            del broken.files[CONFIG]
        else:
            broken.files[CONFIG] = (text, 0o600, 601, 601)
        assert _set(broken, double)[1] == [f"agent-ci registry set failed: config_invalid {CONFIG}"]
    unused = _installed()
    data = unused.json(CONFIG)
    data["repositories"][0].pop("builds")
    unused.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    assert _set(unused, double)[1] == [
        f"agent-ci registry set failed: registry_unused no build rule names an image at {REGISTRY}"
    ]
    outside = _installed()
    data = outside.json(CONFIG)
    data["registries"][REGISTRY]["credential_file"] = str(BASE / "token.json")
    outside.files[CONFIG] = (json.dumps(data).encode(), 0o600, 601, 601)
    assert _set(outside, double)[1][0].startswith("agent-ci registry set failed: credential_file_invalid")
    gone = _installed()
    del gone.users["agentci"]
    assert _set(gone, double)[1] == ["agent-ci registry set failed: directory_unreadable account agentci"]
    assert TOKEN_FILE not in outside.files


def test_registry_set_refuses_a_token_the_registry_refuses() -> None:
    host = _installed()
    code, lines = _set(host, _double(), token="wrong")
    assert (code, lines) == (1, ["agent-ci registry set failed: token_refused token unauthorized"])
    assert TOKEN_FILE not in host.files
    host.root = False
    assert _set(host, _double())[1] == ["agent-ci registry set: run it as root (sudo)"]


def test_registry_set_that_cannot_write() -> None:
    host = _installed()
    del host.dirs[BASE / "registry"]
    del host.dirs[BASE]  # the base is gone: the directory of the token cannot be made
    host.dirs[RECORD_DIR] = (0o700, 0, 0)
    code, lines = _set(host, _double())
    assert (code, lines) == (1, ["agent-ci registry set failed: FileNotFoundError"])


def test_the_command_line_of_registry_set(capsys: pytest.CaptureFixture[str]) -> None:
    host = _installed()
    argv = ["--config", str(CONFIG), "registry", "set", "--host", "ghcr.io", "--username", USERNAME]
    assert main(argv, host=host, read=lambda: TOKEN) == 1  # refused before anything is sent
    assert "registry_unknown ghcr.io" in capsys.readouterr().out
    assert plan_uninstall(host, BASE, CONFIG, purge=True).steps
