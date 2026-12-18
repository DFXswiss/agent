"""The device double of the web suite (`scripts/hub_test_director.py`) with the screenshot data set (`shots_seed.py`).

Same arguments and environment as the original; `SHOTS_REPO` names the checkout whose `scripts/` it loads.

    python director.py --port 8792 --hub http://localhost:8790   (AGENT_HUB_DATABASE and SHOTS_REPO set)
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


def load(name: str, path: Path):  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    scripts = Path(os.environ["SHOTS_REPO"]) / "scripts"
    director = load("hub_test_director", scripts / "hub_test_director.py")
    seed = load("shots_seed", Path(__file__).with_name("shots_seed.py"))
    seed.install(director)
    return int(director.main(sys.argv[1:]) or 0)


if __name__ == "__main__":
    sys.exit(main())
