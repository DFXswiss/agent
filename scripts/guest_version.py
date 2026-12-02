"""The guest version and the digest of the contracts it validates against (HOT-23, HOT-43).

A change to the guest's contracts raises `agent_guest.__version__` (`tests/platform/guest/test_contract_version.py`
explains why). Both values live in two adjacent lines of `src/agent_guest/__init__.py`: `__version__` and
`CONTRACTS_DIGEST`. Before HOT-43 the digest stood in a table of the test, one row per version; two pull requests that
both changed guest contracts then conflicted in three files (`__init__.py`, the table and tests that named the version)
and the merge was resolved by hand. Now they conflict in these two lines only, and the resolution is mechanical: take
the base's two lines, then

    python scripts/guest_version.py --bump

which sets the next minor version after the current one and the digest of the merged contracts. `--check` (default)
exits 1 when the stored digest is not the computed one. Older digests are in the history of the file. Every two pull
requests that change guest contracts still conflict in these lines, and the second needs this step again after the
first is merged (the cause: each pull request picks its version before it is merged).

The guest's contracts are every bundled file below `contracts/guest/` and `contracts/mcp/` and every part of another
bundled file they reference (`$ref`, followed transitively): a new definition in `common.json` that no guest contract
uses changes nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from agent_runner.vm import golden

REPO_ROOT = Path(__file__).resolve().parents[1]
INIT = REPO_ROOT / "src" / "agent_guest" / "__init__.py"
WHOLE = ("guest", "mcp")
VERSION_RE = re.compile(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)
DIGEST_RE = re.compile(r'^CONTRACTS_DIGEST = "([0-9a-f]{64})"$', re.MULTILINE)


def refs(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str):
                yield item
            else:
                yield from refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from refs(item)


def part(document: Any, pointer: str) -> Any:
    for raw in pointer.strip("/").split("/") if pointer.strip("/") else []:
        token = raw.replace("~1", "/").replace("~0", "~")
        document = document[int(token)] if isinstance(document, list) else document[token]
    return document


def guest_contracts() -> dict[str, bytes]:
    """`contracts/<file>` (a whole file below `WHOLE`) or `contracts/<file>#<pointer>` (a referenced part of another
    bundled file) -> its canonical JSON."""
    source = golden.load_source()
    bundled = {path.resolve(): name for name, path in golden._bundle_members(source) if name.startswith("contracts/")}
    whole = {path for path, name in bundled.items() if name.split("/")[1] in WHOLE}
    documents: dict[Path, Any] = {}
    parts: dict[str, bytes] = {}
    todo: list[tuple[Path, str]] = [(path, "") for path in whole]
    while todo:
        path, pointer = todo.pop()
        key = bundled[path] + (f"#{pointer}" if pointer else "")
        if key in parts:
            continue
        if path not in documents:
            documents[path] = json.loads(path.read_text(encoding="utf-8"))
        value = part(documents[path], pointer)
        parts[key] = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        for ref in refs(value):
            file_part, _, target_pointer = ref.partition("#")
            target = (path.parent / file_part).resolve() if file_part else path
            if target in bundled:
                todo.append((target, "" if target in whole else target_pointer))
    return parts


def contracts_digest() -> str:
    """SHA-256 over the sorted `<part> NUL <sha256 of its canonical JSON>` lines of `guest_contracts()`."""
    digest = hashlib.sha256()
    for key, data in sorted(guest_contracts().items()):
        digest.update(f"{key}\0{hashlib.sha256(data).hexdigest()}\n".encode())
    return digest.hexdigest()


def stored(text: str) -> tuple[tuple[int, int, int], str | None]:
    """The version and the digest written in `__init__.py`'s text (`ValueError` without a version line)."""
    version = VERSION_RE.search(text)
    if version is None:
        raise ValueError("no __version__ line")
    digest = DIGEST_RE.search(text)
    numbers = (int(version.group(1)), int(version.group(2)), int(version.group(3)))
    return numbers, None if digest is None else digest.group(1)


def bumped(text: str, digest: str) -> str:
    """`text` with the next minor version and `digest` (a missing digest line is added after the version)."""
    (major, minor, _), found = stored(text)
    text = VERSION_RE.sub(f'__version__ = "{major}.{minor + 1}.0"', text, count=1)
    line = f'CONTRACTS_DIGEST = "{digest}"'
    if found is None:
        return VERSION_RE.sub(lambda match: f"{match.group(0)}\n{line}", text, count=1)
    return DIGEST_RE.sub(line, text, count=1)


def main(argv: Sequence[str] | None = None, init: Path = INIT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bump", action="store_true", help="set the next minor version and the computed digest")
    args = parser.parse_args(argv)
    text = init.read_text(encoding="utf-8")
    computed = contracts_digest()
    if args.bump:
        init.write_text(bumped(text, computed), encoding="utf-8")
        (major, minor, patch), _ = stored(init.read_text(encoding="utf-8"))
        print(f"agent_guest {major}.{minor}.{patch} {computed}")
        return 0
    (major, minor, patch), found = stored(text)
    if found != computed:
        print(f"agent_guest {major}.{minor}.{patch}: stored {found}, computed {computed}: run with --bump")
        return 1
    print(f"agent_guest {major}.{minor}.{patch} {computed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
