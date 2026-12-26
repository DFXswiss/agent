"""The form of the Markdown files: one sentence per line, no long line, no dead link."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")


def anchors(text: str) -> set[str]:
    heads = re.findall(r"^#+ (.+)$", text, re.MULTILINE)
    return {re.sub(r"[^a-z0-9 _-]", "", head.lower()).replace(" ", "-") for head in heads}


def findings(root: Path = ROOT) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.md")):
        text, name = path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()
        for number, line in enumerate(text.splitlines(), 1):
            if len(line) > 400:
                found.append(f"{name}:{number}: longer than 400 characters")
            if re.search(r"[a-z)`][.!?] +[A-Z]", re.sub(r"`[^`]*`", "`x`", line)):
                found.append(f"{name}:{number}: two sentences in one line")
        for link in LINK_RE.findall(text):
            if link.startswith(("http:", "https:")):
                continue
            target, _, anchor = link.partition("#")
            file = (path.parent / target).resolve() if target else path
            if not file.is_file() or (anchor and anchor not in anchors(file.read_text(encoding="utf-8"))):
                found.append(f"{name}: dead link {link}")
    return found


if __name__ == "__main__":
    problems = findings()
    print("\n".join(problems) or "docs: ok")
    raise SystemExit(1 if problems else 0)
