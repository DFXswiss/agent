"""The hub's copy of the visual baseline carry (ADR-1525) is the guard's text, and the pinned adopters stay narrow.

`agent_hub.automerge.rules.visual_copy` holds `agent_cli.a38_visual` below the line `# -- verbatim --` unchanged, so
the guard, the review rule of every merge and the hub's auto-merge decide with the same code. The adopters are the
shipped policy of the carry: each directory must be a narrow screenshot baseline directory (`a38_visual.roots_valid`).
"""

from __future__ import annotations

from pathlib import Path

from agent_cli import a38_visual
from agent_hub.automerge.rules import visual_copy

ROOT = Path(__file__).resolve().parents[2]
MARKER = "# -- verbatim --\n"


def _verbatim(relative: str) -> str:
    text = (ROOT / relative).read_text(encoding="utf-8")
    assert text.count(MARKER) == 1, relative
    return text[text.index(MARKER) :]


def test_the_hub_copy_is_verbatim() -> None:
    assert _verbatim("src/agent_hub/automerge/rules/visual_copy.py") == _verbatim("src/agent_cli/a38_visual.py")


def test_the_adopters_are_narrow_baseline_directories() -> None:
    assert a38_visual.roots_valid(a38_visual.ADOPTERS)
    assert visual_copy.ADOPTERS == a38_visual.ADOPTERS
    assert a38_visual.ADOPTERS == {"dfxswiss/app": ("e2e/screenshots/baseline",)}
