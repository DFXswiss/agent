"""Writes shots/index.md of the screenshot branch: one table per page, app and prototype per width and theme, before.

    python index.py <shots dir> <app head sha> <develop sha> <prototype commit> [<commit of the proto/before images>]
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

WIDTHS = ("1470", "1100", "820", "390")
THEMES = ("light", "dark")


def main(argv: list[str]) -> int:
    root, head, base, proto = Path(argv[0]), argv[1], argv[2], argv[3]
    pages: dict[str, set[str]] = defaultdict(set)
    for path in sorted((root / "app").glob("*.png")):
        page, width, theme = path.stem.rsplit("-", 2)
        pages[page].add(f"{width}-{theme}")
    lines = [
        "# DFX Work: proof screenshots",
        "",
        f"- app: `design/dfx-work` at `{head}` on a seeded test hub (invented names only, no production data)",
        f"- before: `develop` at `{base}`, the same seed, 1470 px light",
        f"- prototype: `bundle/projects/dfx-work/prototype` at `{proto}`, opened from disk",
        "- `app/`, `proto/` and `before/` hold `<page>-<width>-<theme>.png`; long pages are shot whole.",
    ]
    if len(argv) > 4:
        lines.append(f"- the `proto/` and `before/` images were shot in commit `{argv[4]}` of this branch")
    lines.append("")
    for page in sorted(pages):
        lines += [f"## {page}", "", "| variant | app | prototype |", "| --- | --- | --- |"]
        if (root / "before" / f"{page}-1470-light.png").exists():
            lines.append(f"| before 1470 light | [before](before/{page}-1470-light.png) | |")
        for width in WIDTHS:
            for theme in THEMES:
                name = f"{page}-{width}-{theme}.png"
                if f"{width}-{theme}" not in pages[page]:
                    continue
                proto_cell = f"[prototype](proto/{name})" if (root / "proto" / name).exists() else ""
                lines.append(f"| {width} {theme} | [app](app/{name}) | {proto_cell} |")
        lines.append("")
    (root / "index.md").write_text("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
