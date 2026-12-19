"""U-HUB-dfx-app (ADR-1759 section 3): the installed hub package carries `agent_hub/dfx_app/dfx_app.json`.

`agent_hub.dfx_app.identity` loads the file next to its module, so an installed package without it fails with
FileNotFoundError as soon as the App's socket is configured (`tokens.install`). The test builds the wheel from exactly
what the hub image copies (ADR-061 section 2: `pyproject.toml`, README, LICENSE, `src/agent_hub`, `src/agent_core`),
installs it without its dependencies into a directory of its own and, in a separate process that finds `agent_hub`
only there, loads the identity, compares it byte for byte with the source, imports the merge writer and builds the
writer's token source. No credential, no key and no request to GitHub: the token source has no provider and refuses.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
IMAGE_FILES = ("pyproject.toml", "README.md", "LICENSE")
IMAGE_PACKAGES = ("agent_hub", "agent_core")

CHILD = """
import sys
from pathlib import Path
from types import SimpleNamespace

site, source = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
sys.path.insert(0, str(site))
from agent_hub.dfx_app import identity, tokens
from agent_hub.merging import github_writer
from agent_hub.merging.policy import TokenUnavailable

for module in (identity, tokens, github_writer):
    assert Path(module.__file__).resolve().is_relative_to(site), module.__file__
assert identity.PATH.resolve().is_relative_to(site), identity.PATH
assert identity.PATH.read_bytes() == source.read_bytes()
found = identity.load()
assert (found.app_id, found.slug) == (6080269, "dfx-agent"), (found.app_id, found.slug)
hub_tokens = tokens.install(SimpleNamespace(dfx_app=object(), core_repos_org="synthetic-org"))
assert isinstance(hub_tokens, tokens.HubTokens)
writer = github_writer.AppWriter(hub_tokens)
try:
    hub_tokens.token("synthetic-org/synthetic-repo", github_writer.WRITE, org="synthetic-org")
except TokenUnavailable:
    pass
else:
    raise AssertionError("a token without a provider")
print("loaded", found.app_id, found.slug, type(writer).__name__)
"""


def _run(args: list[str], cwd: Path) -> str:
    env = {**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPATH", None)
    done = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=240, check=False)
    assert done.returncode == 0, f"{' '.join(args[:4])}: {done.stdout[-2000:]}{done.stderr[-4000:]}"
    return done.stdout


def test_the_installed_hub_package_loads_the_one_apps_identity_and_the_merge_writer(tmp_path: Path) -> None:
    context = tmp_path / "context"
    (context / "src").mkdir(parents=True)
    for name in IMAGE_FILES:
        shutil.copy2(ROOT / name, context / name)
    for package in IMAGE_PACKAGES:
        shutil.copytree(ROOT / "src" / package, context / "src" / package, ignore=shutil.ignore_patterns("__pycache__"))
    wheels, site = tmp_path / "wheels", tmp_path / "site"
    # without setuptools in this environment pip builds in its own isolated environment, as `pip install .` does
    isolation = ["--no-build-isolation"] if importlib.util.find_spec("setuptools") else []
    _run(
        [sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", *isolation, "-w", str(wheels), str(context)], tmp_path
    )
    (wheel,) = wheels.glob("dfx_agent-*.whl")
    _run(
        [sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--no-index", "--target", str(site), str(wheel)],
        tmp_path,
    )
    assert (site / "agent_hub" / "dfx_app" / "dfx_app.json").is_file()
    source = ROOT / "src" / "agent_hub" / "dfx_app" / "dfx_app.json"
    out = _run([sys.executable, "-c", CHILD, str(site), str(source)], tmp_path)
    assert out.strip() == "loaded 6080269 dfx-agent AppWriter"
