"""The hub test server of the web suite (`scripts/hub_test_server.py` of the checkout in `SHOTS_REPO`) with the
device double of `director.py` (the screenshot data set) in place of the original one.

A fresh throwaway database per start, dropped again when the server stops: every run of the screenshots starts from
the same empty hub, and the seed (`POST /volume/seed` of the double) is the only data.

    SHOTS_REPO=/root/head python server.py --port 8790 --root-key <b64u> --director-port 8792
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


def main() -> int:
    repo = Path(os.environ["SHOTS_REPO"]).resolve()
    sys.path.insert(0, str(repo / "scripts"))
    spec = importlib.util.spec_from_file_location("hub_test_server", repo / "scripts" / "hub_test_server.py")
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    server.DIRECTOR = Path(__file__).resolve().with_name("director.py")
    return int(server.main(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
