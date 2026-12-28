"""The three copies of the platform instruction "fix merge conflicts" v3 are one text (ADR-1088 section 9).

The hub (`agent_hub/autofix/instruction.py`), the tool and the runner (`agent_runner/github/fix_instruction.py`) and the
web (`web/src/core/pulls/instruction.ts`) each hold the text, because no package may import another's
(`test_import_boundaries`). The two Python modules are byte-equal below their docstrings; the web's lines, version,
shown characters and reason line are the same text. The E2E-65 spec, which asserts the prompt exactly, expects that text
as well.
"""

from __future__ import annotations

import re
from pathlib import Path

from agent_hub.autofix import instruction as hub
from agent_runner.github import fix_instruction as runner

ROOT = Path(__file__).resolve().parents[2]
HUB = ROOT / "src/agent_hub/autofix/instruction.py"
RUNNER = ROOT / "src/agent_runner/github/fix_instruction.py"
WEB = ROOT / "web/src/core/pulls/instruction.ts"
E2E_65 = ROOT / "e2e/platform/specs/e2e-65-fix-conflicts.spec.ts"
JS_STRING = re.compile(r"'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\"|`((?:\\.|[^`\\])*)`")
ORDER = "01930033-0000-7000-8000-000000001088"


def _code(path: Path) -> bytes:
    """The module below its docstring."""
    source = path.read_bytes()
    return source.split(b'"""\n', 1)[1]


def _web(text: str) -> str:
    return (
        text.replace("\\'", "'")
        .replace("${INSTRUCTION_VERSION}", str(hub.INSTRUCTION_VERSION))
        .replace("${repo}", "{repo}")
        .replace("${number}", "{number}")
    )


def test_the_hub_and_the_runner_hold_the_same_module() -> None:
    assert _code(HUB) == _code(RUNNER)
    assert (hub.INSTRUCTION, hub.REASON, hub.SHA_SHOWN, hub.INSTRUCTION_VERSION) == (
        runner.INSTRUCTION,
        runner.REASON,
        runner.SHA_SHOWN,
        runner.INSTRUCTION_VERSION,
    )
    made = {"base_ref": "develop", "base_sha": "a" * 40, "head_sha": "b" * 40, "order_id": ORDER}
    assert hub.ordered("o/n", 7, **made) == runner.ordered("o/n", 7, **made)
    assert hub.ordered("o/n", 7, **made).endswith(f"on head {'b' * 12} (order {ORDER}).")


def test_the_order_repairs_the_conflict_at_once() -> None:
    """ADR-1088, amendment of 2026-12-27: the session merges itself, a workspace with other work goes to a new subagent,
    and the merge is pushed before the tests run."""
    steps = {line.split(". ", 1)[0]: line for line in hub.INSTRUCTION.split("\n")[1:]}
    assert list(steps) == [str(number) for number in range(10)]
    assert "yourself, at once; never leave the merge to a subagent whose turn still runs" in steps["1"]
    assert "workspace_dirty, neither wait nor discard anything" in steps["3"]
    assert "start a new subagent (subagent.request) at once, whose empty workspace takes steps 1 to 5" in steps["3"]
    assert "github.commit with merge: true" in steps["5"]
    assert "github.push of that commit to the same branch, both at once and before any test" in steps["5"]
    assert "under the rules of step 8 and which then ends its turn with the pushed SHA as its answer." in steps["3"]
    assert steps["8"].startswith("8. Never merge, close or force-push the pull request;")
    assert "tell a subagent that works on this branch that the branch moved" in steps["5"]
    assert "for the new subagent of step 3 the session that started it does this" in steps["5"]
    assert steps["6"].startswith("6. After the push run the targeted tests of the files the merge changed")
    assert "the subagent of step 3 does this only as the next instruction of the session that started it" in steps["6"]
    assert [number for number, line in steps.items() if "targeted tests" in line] == ["6"]


def test_the_web_holds_the_same_text() -> None:
    source = WEB.read_text(encoding="utf-8")
    version = re.search(r"export const INSTRUCTION_VERSION = (\d+);", source)
    shown = re.search(r"export const SHORT_SHA = (\d+);", source)
    assert version is not None
    assert shown is not None
    assert (int(version.group(1)), int(shown.group(1))) == (hub.INSTRUCTION_VERSION, hub.SHA_SHOWN)
    array = source.split("return [", 1)[1].split("].join('\\n')", 1)[0]
    lines = [_web(next(item for item in match.groups() if item is not None)) for match in JS_STRING.finditer(array)]
    assert "\n".join(lines) == hub.INSTRUCTION
    reason = source.split("function reasonLine", 1)[1].split("return `", 1)[1].split("`;", 1)[0]
    web_reason = (
        reason.replace("${reason.baseRef}", "{base_ref}")
        .replace("${baseSha}", "{base_sha}")
        .replace("${headSha}", "{head_sha}")
        .replace("${reason.orderId}", "{order_id}")
    )
    assert web_reason == hub.REASON


def test_the_e2e_65_spec_expects_the_same_text() -> None:
    """E2E-65 asserts the prompt of "Fix conflicts" and `pr fix-conflicts` exactly (07-testing.md): its text is v3
    without the reason line, and its version the hub's (defect 1 of Review 2 at 8d37cda)."""
    source = E2E_65.read_text(encoding="utf-8")
    version = re.search(r"const INSTRUCTION_VERSION = (\d+);", source)
    assert version is not None
    assert int(version.group(1)) == hub.INSTRUCTION_VERSION
    array = source.split("const instruction = (repo: string, number: number): string =>", 1)[1]
    array = array.split("[", 1)[1].split("].join('\\n')", 1)[0]
    lines = [_web(next(item for item in match.groups() if item is not None)) for match in JS_STRING.finditer(array)]
    assert "\n".join(lines) == hub.INSTRUCTION
    assert "instruction_version: INSTRUCTION_VERSION," in source
