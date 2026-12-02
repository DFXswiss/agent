"""A speedscope profile of py-spy as a flame graph and a list of the hottest frames (05-runner.md section 5.6).

`agent-platform device profile` writes py-spy's speedscope JSON as it came and, next to it, an SVG flame graph made
here (`svg`), so an operator needs no other tool; https://www.speedscope.app opens the JSON. `top` lists the functions
with the most self time (samples in which the function was the innermost frame), over all threads.

speedscope (https://github.com/jlfwong/speedscope, `file-format-schema.json`): `shared.frames` holds `{name, file?,
line?}`; every profile of `type` `sampled` holds `samples` (frame indices, outermost first) and `weights`. py-spy
writes one profile per thread and one frame per line; here a frame is its function (`name (file)`), so the lines of a
function add up. Anything else in the file is ignored; a file that is not such a document is `ValueError`.
"""

from __future__ import annotations

import html
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

WIDTH = 1200
ROW = 16
MIN_WIDTH = 0.3
"""Frames narrower than this (pixels) are left out of the picture, so its size stays bounded."""
TOP = 15


@dataclass
class Node:
    name: str
    weight: float = 0.0
    children: dict[str, Node] = field(default_factory=dict)


def _frames(document: Mapping[str, Any]) -> list[str]:
    shared = document.get("shared")
    frames = shared.get("frames") if isinstance(shared, dict) else None
    if not isinstance(frames, list):
        raise ValueError("frames")
    names = []
    for frame in frames:
        if not isinstance(frame, dict) or not isinstance(frame.get("name"), str):
            raise ValueError("frame")
        where = frame.get("file")
        names.append(f"{frame['name']} ({where})" if isinstance(where, str) and where else frame["name"])
    return names


def samples(document: object) -> Iterator[tuple[str, list[str], float]]:
    """`(thread, stack outermost first, weight)` of every sample of every sampled profile."""
    if not isinstance(document, dict):
        raise ValueError("document")
    names = _frames(document)
    profiles = document.get("profiles")
    if not isinstance(profiles, list):
        raise ValueError("profiles")
    for profile in profiles:
        if not isinstance(profile, dict) or profile.get("type") != "sampled":
            continue
        stacks, weights = profile.get("samples"), profile.get("weights")
        if not isinstance(stacks, list) or not isinstance(weights, list) or len(stacks) != len(weights):
            raise ValueError("samples")
        thread = str(profile.get("name", ""))
        for stack, weight in zip(stacks, weights, strict=True):
            if not isinstance(stack, list) or not all(type(i) is int and 0 <= i < len(names) for i in stack):
                raise ValueError("stack")
            if type(weight) not in (int, float) or weight < 0:
                raise ValueError("weight")
            yield thread, [names[i] for i in stack], float(weight)


def load(data: bytes) -> dict[str, Any]:
    """The speedscope document of `data`; `ValueError` when it is not JSON or not such a document."""
    document = json.loads(data.decode("utf-8"))
    for _sample in samples(document):
        pass
    return dict(document)


def tree(document: Mapping[str, Any]) -> Node:
    """One tree: the root, then a node per thread, then the stacks."""
    root = Node("all")
    for thread, stack, weight in samples(document):
        root.weight += weight
        node = root.children.setdefault(thread, Node(thread))
        node.weight += weight
        for name in stack:
            node = node.children.setdefault(name, Node(name))
            node.weight += weight
    return root


def top(document: Mapping[str, Any], count: int = TOP) -> list[dict[str, Any]]:
    """The `count` functions with the most self time: `{frame, self, share}` - `self` in the profile's unit (py-spy:
    seconds of samples), `share` the percent of all samples."""
    own: dict[str, float] = {}
    total = 0.0
    for _thread, stack, weight in samples(document):
        total += weight
        if stack:
            own[stack[-1]] = own.get(stack[-1], 0.0) + weight
    ranked = sorted(own.items(), key=lambda item: (-item[1], item[0]))[:count]
    return [
        {"frame": name, "self": round(weight, 3), "share": round(100.0 * weight / total, 2) if total else 0.0}
        for name, weight in ranked
    ]


def _depth(node: Node) -> int:
    return 1 + max((_depth(child) for child in node.children.values()), default=0)


def _color(name: str) -> str:
    seed = sum(name.encode("utf-8")) % 60
    return f"rgb(230,{110 + seed * 2},{40 + seed})"


def _boxes(node: Node, out: list[str], *, x: float, depth: int, scale: float, height: int) -> None:
    width = node.weight * scale
    if width < MIN_WIDTH:
        return
    y = height - (depth + 1) * ROW
    label = html.escape(node.name, quote=True)
    text = html.escape(node.name[: max(0, int(width // 7) - 1)], quote=False) if width > 21 else ""
    out.append(
        f'<g><title>{label} ({node.weight:g})</title><rect x="{x:.2f}" y="{y}" width="{width:.2f}" height="{ROW - 1}" '
        f'fill="{_color(node.name)}"/><text x="{x + 3:.2f}" y="{y + ROW - 4}">{text}</text></g>'
    )
    for child in sorted(node.children.values(), key=lambda found: found.name):
        _boxes(child, out, x=x, depth=depth + 1, scale=scale, height=height)
        x += child.weight * scale


def svg(document: Mapping[str, Any], title: str) -> str:
    """The flame graph (outermost frame at the bottom, width = samples) as a self-contained SVG."""
    root = tree(document)
    height = (_depth(root) + 2) * ROW
    scale = WIDTH / root.weight if root.weight else 0.0
    boxes: list[str] = []
    _boxes(root, boxes, x=0.0, depth=0, scale=scale, height=height)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" font-family="monospace" '
        f'font-size="11">\n<text x="4" y="{ROW - 3}">{html.escape(title, quote=False)}</text>\n'
        + "\n".join(boxes)
        + "\n</svg>\n"
    )
