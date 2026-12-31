"""`python -m agent_gitmirror`: run the Git mirror until `SIGTERM` or `SIGINT`.

The exit code is 0 after a stop and 2 for a setting that is missing, unknown or malformed, or a start that a setting
makes impossible; the message names the setting, never its value.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Sequence

from agent_gitmirror import __version__
from agent_gitmirror.service import Service
from agent_gitmirror.settings import SettingsError, load


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-gitmirror", description="The read-only Git mirror.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        service = Service(load(os.environ))
    except SettingsError as error:
        print(f"agent-gitmirror: {error}", file=sys.stderr)
        return 2
    stopped = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_args: stopped.set())
    service.start()
    stopped.wait()
    service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
