"""No pull request event starts a heavy suite any more (ADR-863): this file only keeps the old gate copies held.

No workflow runs a heavy suite, not on an order either; their workflow files are gone (ADR-4554). Since ADR-902 the
light checks (`platform-static.yml`, `platform-pr-check.yml`) start only through the gate `ci after review 1` after a
Review 1 comment of the head. The release workflow
`platform-review-hold.yml` and its signal `platform-ci-signal.yml` are gone: nothing is held, so nothing is released.

A workflow file from before this change can still run - a re-run of an old run, or a pull request whose merge with its
base still carries the old `test.yml` or `platform-runner.yml`. Its job `review 1` runs this file from the default
branch (`gate --output "$GITHUB_OUTPUT"`, or `gate` with the exit code of the gate before ADR-823). A missing file would
answer `released=true` there and start the heavy jobs, so this file stays and answers `released=false` for every event:
the heavy jobs of an old copy are skipped, whatever its labels. `release` releases nothing.

    python3 -P scripts/review_hold.py gate [--output FILE]
    python3 -P scripts/review_hold.py release
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

HELD = "no workflow runs a heavy suite (ADR-4554)"
"""Why every old gate copy is held."""


def main(argv: Sequence[str] | None = None) -> int:
    """`gate --output FILE`: appends `released=false` to FILE and exits 0, so the old copy skips its heavy jobs. `gate`
    without `--output`: exits 1, the hold of the gate before ADR-823. `release`: exits 0 and starts nothing."""
    parser = argparse.ArgumentParser(prog="review_hold.py")
    parser.add_argument("command", choices=("gate", "release"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    if args.command == "release":
        print(f"nothing to release: {HELD}")
        return 0
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.write("released=false\n")
        print(f"CI trigger: {HELD}: heavy CI held")
        return 0
    print(f"::error title=review 1::{HELD}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
