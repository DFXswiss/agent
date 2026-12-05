"""Compute the contracts version (docs/platform/spec/07-testing.md section 4).

The version is the SHA-256 over the manifest lines `<sha256 of the file>  <relative path>\\n` of every file under
`contracts/` except a root-level `VERSION`, sorted by POSIX path. It is computed on demand and never stored: a
committed value would be rewritten by every pull request that touches `contracts/` and conflict with all the others
after each merge. CON-04 of the E2E orchestrator runs this script in the hub's and in the runner's checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path

SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", ".pytest_cache"})
DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "contracts"


def contract_files(root: Path) -> list[str]:
    """The POSIX paths, relative to `root`, of every hashed file in sorted order."""
    found = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if not path.is_file() or SKIPPED_DIRS.intersection(rel.parts[:-1]):
            continue
        if rel.name == ".DS_Store" or rel.as_posix() == "VERSION":
            continue
        found.append(rel.as_posix())
    return sorted(found)


def compute(root: Path) -> str:
    manifest = hashlib.sha256()
    for rel in contract_files(root):
        digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        manifest.update(f"{digest}  {rel}\n".encode())
    return manifest.hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="print the contracts version")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"{args.root}: no contracts directory", file=sys.stderr)
        return 2
    print(compute(args.root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
