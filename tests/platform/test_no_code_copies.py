"""The hub stores no copies of code (owner decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren
speichern, das macht git"; ADR-080 and ADR-631, addenda of 2026-12-12): a net over the sources that no code path writes
an object of kind `log` or `workspace` with content. The behaviour itself is tested where it lives: the hub refuses such
a chunk and its commit (`hub/contexts/test_logs.py`), a registration with `workspace_copy`
(`hub/operations/test_no_workspace_copy.py`); the runner seals and sends no log
(`runner/contexts/test_checkpoint.py`, `runner/workvm/test_testrun.py`, `runner/ci/test_area.py`) and hands no run
(`runner/operations/test_hardening.py`)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def _sources(package: str) -> dict[str, str]:
    return {
        str(path.relative_to(SRC)): path.read_text(encoding="utf-8") for path in sorted((SRC / package).rglob("*.py"))
    }


def test_the_handover_and_the_log_upload_are_gone() -> None:
    for gone in ("agent_runner/handover", "agent_hub/handover", "agent_runner/contexts/logs.py"):
        assert not (SRC / gone).exists(), gone
    for package in ("agent_runner", "agent_hub", "agent_platform"):
        for name, text in _sources(package).items():
            for pattern in (
                r"\bstore_log\(",
                r"\bcopy_for\(",
                r"[\"']workspace_copy[\"']\]?\s*[:=]",
                r"\.workspace_copy\b",
                r"(from|import) agent_(hub|runner)\.handover\b",
                r"\bfetch_export\(",
            ):
                assert not re.search(pattern, text), (name, pattern)


def test_the_hub_inserts_only_checkpoints() -> None:
    """Every statement that creates an object or a chunk lies in `agent_hub/contexts/store.py`, and the object is
    created with the constant kind `context` (`CONTEXT`); no other module writes a chunk."""
    writers = {
        name: text
        for name, text in _sources("agent_hub").items()
        if re.search(r"INSERT INTO hub\.context_(object|chunk)\b", text)
    }
    assert set(writers) == {"agent_hub/contexts/store.py"}
    text = writers["agent_hub/contexts/store.py"]
    assert text.count("INSERT INTO hub.context_object") == 1
    flat = " ".join(text.split())  # the values of the insert stand on a line each
    assert 'state, created_at," " updated_at, kind, child) VALUES (' in flat
    assert "session.task_id, session.session_id, device, now, now, CONTEXT, session.child, )" in flat
    assert 'CONTEXT = "context"' in text
    assert not re.search(r"INSERT INTO hub\.ci_handover|SET handed_to", "\n".join(_sources("agent_hub").values()))


def test_the_runner_sends_no_log_and_no_workspace() -> None:
    """No chunk body of the runner names a kind: every upload is a checkpoint (`checkpoint.Checkpointer._send`), and a
    log an older runner sealed ends before it (`upload`)."""
    for name, text in _sources("agent_runner").items():
        assert not re.search(r"""["']kind["']\]\s*=\s*["'](log|workspace)["']""", text), name
        assert not re.search(r"""["']kind["']:\s*["'](log|workspace)["']""", text), name
    checkpoint = (SRC / "agent_runner/contexts/checkpoint.py").read_text(encoding="utf-8")
    assert 'if obj.kind != "context":' in checkpoint
