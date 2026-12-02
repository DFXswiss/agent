"""The flame graph and the hottest frames of a py-spy speedscope profile (05-runner.md section 5.6)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from agent_platform import flamegraph

from .fakes.speedscope import SPEEDSCOPE


def document(**changes: Any) -> dict[str, Any]:
    return {**json.loads(json.dumps(SPEEDSCOPE)), **changes}


def test_samples_are_read_per_thread_outermost_first() -> None:
    found = list(flamegraph.samples(SPEEDSCOPE))
    assert found[0] == (
        "MainThread",
        ["<module> (/opt/agent-guest/agent_guest/control.py)", "wait (/usr/lib/python3.12/threading.py)"],
        1.0,
    )
    assert len(found) == 3  # the evented profile is ignored


def test_the_hottest_functions_by_self_time() -> None:
    assert flamegraph.top(SPEEDSCOPE) == [
        {"frame": "wait (/usr/lib/python3.12/threading.py)", "self": 2.0, "share": 66.67},
        {"frame": "_watch (/opt/agent-guest/agent_guest/sessions.py)", "self": 1.0, "share": 33.33},
    ]
    assert flamegraph.top(SPEEDSCOPE, 1)[0]["self"] == 2.0
    empty = document(profiles=[{"type": "sampled", "name": "t", "samples": [[]], "weights": [0]}])
    assert flamegraph.top(empty) == []
    # the lines of one function add up; a frame without a file (py-spy's thread frame of --threads) is named alone
    shared = [{"name": "f", "file": ""}, {"name": "g", "file": "x.py", "line": 1}, {"name": "g", "file": "x.py"}]
    frames = document(shared={"frames": [*shared, {"name": "h"}]})
    frames["profiles"] = [{"type": "sampled", "samples": [[0], [1], [2], [3]], "weights": [0.02, 0.01, 0.01, 0.01]}]
    assert flamegraph.top(frames) == [
        {"frame": "f", "self": 0.02, "share": 40.0},
        {"frame": "g (x.py)", "self": 0.02, "share": 40.0},
        {"frame": "h", "self": 0.01, "share": 20.0},
    ]


def test_the_svg_is_a_flame_graph_of_all_threads() -> None:
    text = flamegraph.svg(SPEEDSCOPE, "profile-control <arp>")
    root = ET.fromstring(text)
    titles = [element.text for element in root.iter("{http://www.w3.org/2000/svg}title")]
    assert titles[:2] == ["all (3)", "MainThread (3)"]
    assert "wait (/usr/lib/python3.12/threading.py) (2)" in titles
    assert "profile-control &lt;arp&gt;" in text
    widths = [float(rect.get("width", "0")) for rect in root.iter("{http://www.w3.org/2000/svg}rect")]
    assert widths[0] == flamegraph.WIDTH


def test_tiny_frames_are_left_out_and_an_empty_profile_is_drawn_empty() -> None:
    many = document()
    many["profiles"] = [
        {"type": "sampled", "name": "t", "samples": [[0, 1]] * 10000 + [[0, 2]], "weights": [1] * 10001}
    ]
    assert "_watch" not in flamegraph.svg(many, "t")
    assert "<rect" not in flamegraph.svg(document(profiles=[]), "t")


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"profiles": []},
        {"shared": {"frames": [1]}, "profiles": []},
        {"shared": {"frames": []}, "profiles": {}},
        {"shared": {"frames": [{"name": "f"}]}, "profiles": [{"type": "sampled", "samples": [[0]], "weights": []}]},
        {"shared": {"frames": [{"name": "f"}]}, "profiles": [{"type": "sampled", "samples": [[1]], "weights": [1]}]},
        {"shared": {"frames": [{"name": "f"}]}, "profiles": [{"type": "sampled", "samples": [0], "weights": [1]}]},
        {"shared": {"frames": [{"name": "f"}]}, "profiles": [{"type": "sampled", "samples": [[0]], "weights": [-1]}]},
        {"shared": {"frames": [{"name": "f"}]}, "profiles": [{"type": "sampled", "samples": [[0]], "weights": ["1"]}]},
    ],
)
def test_anything_but_a_speedscope_document_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match=r"^(document|frames|frame|profiles|samples|stack|weight)$"):
        flamegraph.load(json.dumps(bad).encode())


def test_load_returns_the_document() -> None:
    assert flamegraph.load(json.dumps(SPEEDSCOPE).encode()) == SPEEDSCOPE
    with pytest.raises(UnicodeDecodeError):
        flamegraph.load(b"\xff")
