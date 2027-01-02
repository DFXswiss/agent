"""The lanes of the web end-to-end suite migrate one after another (`scripts/hub_test_server.py`): seven full
migrations at once overflowed the shared lock table of the CI server (`out of shared memory`, run 49758860974)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.conftest import admin_params

REPO_ROOT = Path(__file__).resolve().parents[3]


def server() -> ModuleType:
    """`scripts/hub_test_server.py` (scripts/ is no package)."""
    name = "hub_test_server"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_a_lane_waits_while_another_lane_migrates() -> None:
    module = server()
    params = admin_params()
    entered = threading.Event()

    def second_lane() -> None:
        with module.one_migration_at_a_time(params):
            entered.set()

    with module.one_migration_at_a_time(params):
        waiter = threading.Thread(target=second_lane)
        waiter.start()
        assert not entered.wait(0.5)
    assert entered.wait(30)
    waiter.join(timeout=30)


def test_a_lane_that_fails_while_it_migrates_lets_the_next_one_go() -> None:
    module = server()
    params = admin_params()
    with pytest.raises(RuntimeError), module.one_migration_at_a_time(params):
        raise RuntimeError("migrate failed")
    started = time.monotonic()
    with module.one_migration_at_a_time(params):
        pass
    assert time.monotonic() - started < 5


def test_the_test_hub_runs_every_job_but_the_pull_reader_and_the_merge_holds() -> None:
    """Without a GitHub App the pull reader would write each seeded repository back to `not_configured`, and the job of
    the merge holds would hold each seeded pull request with `executor_unavailable`."""
    start = "runpy.run_module('agent_hub', run_name='__main__', alter_sys=True)\n"
    launch: str = server().LAUNCH
    assert launch.endswith(start)
    names = (
        "from agent_hub.registry import JOBS, concat_sequences\nprint(*(job.name for job in concat_sequences(JOBS)))\n"
    )
    program = launch.removesuffix(start) + names
    printed = subprocess.run(
        [sys.executable, "-c", program, "1", "1", "1"], capture_output=True, text=True, check=True
    ).stdout.split()
    left_out = {"pulls.read", "evaluation.hold"}
    assert left_out <= {job.name for job in concat_sequences(JOBS)}
    assert printed == [job.name for job in concat_sequences(JOBS) if job.name not in left_out]
    assert {"pulls.sync_repos", "evaluation.decide"} <= set(printed)


INHERITED = {
    "PATH": "/usr/bin",
    "AGENT_HUB_RELEASE_TRUST_DIR": "/inherited/trust",
    "AGENT_HUB_RELEASE_TRUST_FIXTURE": "1",
    "AGENT_HUB_DATABASE": "postgresql://inherited/db",
}
"""A caller's environment with inherited hub settings, which the test hub never takes."""
BASE_ARGS = ["--port", "20262", "--root-key", "k"]


def _hub_environment(argv: list[str]) -> dict[str, str]:
    module = server()
    return dict(module.hub_environment(INHERITED, module.arguments(argv), "postgresql://writer/t", "s" * 64))


def test_without_the_option_the_test_hub_has_no_release_trust() -> None:
    """ADR-1821: no fixture and no trusted directory unless the caller names one; an inherited one never passes."""
    env = _hub_environment(BASE_ARGS)
    assert "AGENT_HUB_RELEASE_TRUST_DIR" not in env
    assert "AGENT_HUB_RELEASE_TRUST_FIXTURE" not in env
    assert env["AGENT_HUB_DATABASE"] == "postgresql://writer/t"
    assert env["PATH"] == "/usr/bin"
    assert {key for key in env if key.startswith("AGENT_HUB_")} == {
        "AGENT_HUB_PUBLIC_URL",
        "AGENT_HUB_DATABASE",
        "AGENT_HUB_SIGNING_KEY",
        "AGENT_HUB_HUB_KEY_ID",
        "AGENT_HUB_PLATFORM_ROOT_KEY",
        "AGENT_HUB_HOST",
        "AGENT_HUB_TRUSTED_PROXIES",
        "AGENT_HUB_PORT",
        "AGENT_HUB_MODEL_CATALOG",
    }


def test_the_option_sets_both_fixture_settings_to_its_directory_only(tmp_path: Path) -> None:
    env = _hub_environment([*BASE_ARGS, "--release-trust-fixture-dir", str(tmp_path)])
    assert env["AGENT_HUB_RELEASE_TRUST_DIR"] == str(tmp_path)  # never the inherited /inherited/trust
    assert env["AGENT_HUB_RELEASE_TRUST_FIXTURE"] == "1"
    assert server().child_base(INHERITED) == {"PATH": "/usr/bin"}  # the helpers' environment as well


def test_the_test_hub_gets_the_blob_store_the_script_creates() -> None:
    """ADR-5846: the hub refuses to start without a directory for the bytes of context objects."""
    module = server()
    args = module.arguments(BASE_ARGS)
    given = module.hub_environment(INHERITED, args, "postgresql://writer/t", "s" * 64, "/tmp/store")
    assert given == {**_hub_environment(BASE_ARGS), "AGENT_HUB_BLOB_STORE_DIR": "/tmp/store"}


@pytest.mark.parametrize("value", ["relative/trust", "/does/not/exist", "file"])
def test_the_option_takes_only_an_existing_absolute_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    if value == "file":
        value = str(tmp_path / "trust.txt")
        Path(value).write_text("x")
    with pytest.raises(SystemExit) as refused:
        server().arguments([*BASE_ARGS, "--release-trust-fixture-dir", value])
    assert refused.value.code == 2
    assert "--release-trust-fixture-dir" in capsys.readouterr().err
