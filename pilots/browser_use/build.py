"""Build the browser_evaluate expressions of the Browser Use pilot helpers (pilots/browser_use/README.md).

`helpers.js` holds the helpers between `// @helper <name> [uses=a,b]` and `// @end`, and the shared functions they use
between `// @shared <name>` and `// @end`. One expression is

    /*dfx-bu:<name>@<sha8>*/(async()=>{<shared>;return(<helper>)(<args>)})()

`sha8` is the first eight hex digits of the SHA-256 of the expression with the placeholder `__ARGS__` in place of the
arguments, so the `browser.action` record (which keeps the first 1024 characters of the expression) names the helper
and the exact code that ran. The arguments are one JSON object; nothing else is spliced into the code.

    python3 pilots/browser_use/build.py                 # write dist/helpers.json and dist/HELPERS.md
    python3 pilots/browser_use/build.py --check         # exit 1 when dist/ is not what helpers.js gives
    python3 pilots/browser_use/build.py expr tables '{"max_rows": 50}'
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "helpers.js"
DIST = HERE / "dist"
PLACEHOLDER = "__ARGS__"
PREFIX = "dfx-bu"
RECORD_TEXT_LIMIT = 1024
"""`EVENT_TEXT_LIMIT` of src/agent_runner/workvm/browser.py: the record keeps this much of the expression."""
EXPRESSION_LIMIT = 65536
"""`maxLength` of `expression` in contracts/mcp/tools/browser_evaluate.input.json."""
MARKER = re.compile(r"^// @(helper|shared) ([a-z_]+)(?: uses=([a-z_,]+))?$")
HEADER = re.compile(r"^/\*" + PREFIX + r":([a-z_]+)@([0-9a-f]{8})\*/")


class BuildError(ValueError):
    """`helpers.js` or a call does not follow the rules above."""


@dataclass(frozen=True)
class Helper:
    name: str
    template: str
    sha8: str
    doc: str

    def expression(self, args: dict[str, Any] | None = None) -> str:
        return render(self, args)


def _compact(lines: list[str]) -> tuple[str, str]:
    """`(code, doc)`: the lines without whole-line comments and indentation, and the comment lines as text."""
    code: list[str] = []
    doc: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("//"):
            doc.append(stripped[2:].strip())
            continue
        code.append(stripped)
    return "\n".join(code), " ".join(doc)


def _opening(line: str, number: int, known: set[str]) -> tuple[str, str, list[str]] | None:
    """`(kind, name, uses)` of a start marker, None for a line outside the blocks."""
    found = MARKER.match(line)
    if not found:
        if line.startswith("// @"):
            raise BuildError(f"line {number}: unknown marker {line!r}")
        return None
    kind, name, uses = found.groups()
    if name in known:
        raise BuildError(f"line {number}: {name} is defined twice")
    if kind == "shared" and uses:
        raise BuildError(f"line {number}: a shared function names no uses")
    return kind, name, uses.split(",") if uses else []


def parse(text: str) -> tuple[dict[str, str], dict[str, tuple[list[str], str, str]]]:
    """`(shared, helpers)`: shared code by name; per helper its `uses`, code and doc."""
    shared: dict[str, str] = {}
    helpers: dict[str, tuple[list[str], str, str]] = {}
    current: tuple[str, str, list[str]] | None = None
    body: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if current is None:
            current = _opening(line, number, set(shared) | set(helpers))
            body = []
            continue
        if line == "// @end":
            kind, name, uses = current
            code, doc = _compact(body)
            if not code:
                raise BuildError(f"line {number}: {name} has no code")
            if kind == "shared":
                shared[name] = code
            else:
                helpers[name] = (uses, code, doc)
            current = None
            continue
        if line.startswith("// @"):
            raise BuildError(f"line {number}: {line!r} inside {current[1]}")
        body.append(line)
    if current is not None:
        raise BuildError(f"{current[1]} has no // @end")
    for name, (uses, _, _) in helpers.items():
        for used in uses:
            if used not in shared:
                raise BuildError(f"{name} uses {used}, which is not a shared function")
    return shared, helpers


def load(text: str | None = None) -> dict[str, Helper]:
    """The helpers of `helpers.js` (or of `text`) by name."""
    shared, helpers = parse(SOURCE.read_text(encoding="utf-8") if text is None else text)
    result: dict[str, Helper] = {}
    for name, (uses, code, doc) in helpers.items():
        prelude = "".join(shared[used] + "\n" for used in uses)
        inner = f"(async()=>{{\n{prelude}return({code})({PLACEHOLDER})}})()"
        sha8 = hashlib.sha256(inner.encode("utf-8")).hexdigest()[:8]
        template = f"/*{PREFIX}:{name}@{sha8}*/{inner}"
        if len(template) > EXPRESSION_LIMIT // 2:
            raise BuildError(f"{name} is too long for browser_evaluate ({len(template)} characters)")
        result[name] = Helper(name=name, template=template, sha8=sha8, doc=doc)
    return result


def render(helper: Helper, args: dict[str, Any] | None = None) -> str:
    """The expression of one call: the arguments as one JSON object."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise BuildError("the arguments are one JSON object")
    encoded = json.dumps(args, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    expression = helper.template.replace(PLACEHOLDER, encoded, 1)
    if len(expression) > EXPRESSION_LIMIT:
        raise BuildError(f"the expression is longer than browser_evaluate accepts ({len(expression)} characters)")
    return expression


def identify(expression: str) -> tuple[str, str] | None:
    """`(name, sha8)` of a recorded expression (the first `RECORD_TEXT_LIMIT` characters suffice), else None."""
    found = HEADER.match(expression[:RECORD_TEXT_LIMIT])
    return (found.group(1), found.group(2)) if found else None


def catalog(helpers: dict[str, Helper]) -> dict[str, Any]:
    return {
        "schema": "dfx-bu-helpers/v1",
        "placeholder": PLACEHOLDER,
        "helpers": {
            name: {"sha8": h.sha8, "chars": len(h.template), "doc": h.doc, "template": h.template}
            for name, h in sorted(helpers.items())
        },
    }


def markdown(helpers: dict[str, Helper]) -> str:
    parts = [
        "# Helper expressions (generated by build.py, do not edit)\n",
        f"Replace `{PLACEHOLDER}` with one JSON object of arguments (`{{}}` for none) and pass the whole text as",
        "`expression` to `browser_evaluate` (with `snapshot: false`). The first comment names the helper and its",
        "version in the browser.action record.\n",
    ]
    for name, h in sorted(helpers.items()):
        parts.append(f"## {name}\n\n{h.doc}\n\n```js\n{h.template}\n```\n")
    return "\n".join(parts)


def outputs(helpers: dict[str, Helper]) -> dict[Path, str]:
    return {
        DIST / "helpers.json": json.dumps(catalog(helpers), indent=2, ensure_ascii=False) + "\n",
        DIST / "HELPERS.md": markdown(helpers),
    }


def main(argv: list[str]) -> int:
    helpers = load()
    if argv[:1] == ["expr"]:
        if len(argv) not in (2, 3) or argv[1] not in helpers:
            print(f"usage: build.py expr <{'|'.join(sorted(helpers))}> ['<json object>']", file=sys.stderr)
            return 2
        print(render(helpers[argv[1]], json.loads(argv[2]) if len(argv) == 3 else {}))
        return 0
    wanted = outputs(helpers)
    if argv == ["--check"]:
        stale = [str(p.relative_to(HERE)) for p, t in wanted.items() if not p.exists() or p.read_text("utf-8") != t]
        if stale:
            print("stale: " + ", ".join(stale) + " (run python3 pilots/browser_use/build.py)", file=sys.stderr)
            return 1
        return 0
    if argv:
        print("usage: build.py [--check | expr <name> ['<json>']]", file=sys.stderr)
        return 2
    DIST.mkdir(exist_ok=True)
    for path, text in wanted.items():
        path.write_text(text, encoding="utf-8")
    print(f"{len(helpers)} helpers: " + ", ".join(f"{n}@{h.sha8}" for n, h in sorted(helpers.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
