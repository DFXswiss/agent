"""U-GST-contract-version: the contracts a guest validates against belong to its version (HOT-23, HOT-43).

A guest checks the runner's answers and requests against the contracts bundled into its golden and refuses what they
do not allow (`request_invalid`); the tool call of the session then times out. On 2026-11-26 `get_context` failed
that way on every VM of the previous golden: KOR-52 added `agent` and `children` to the answer, the guest version
stayed 0.4.0, and the runner could not tell the old guests from the new ones.

So a change to the guest's contracts raises `agent_guest.__version__`, and the runner gives new fields only to guests
from that version (`agent_runner.subagents.guest_features`). The digest of the contracts stands next to the version
in `src/agent_guest/__init__.py` (`CONTRACTS_DIGEST`); `scripts/guest_version.py` computes it and, with `--bump`, sets
the next version with it. Before HOT-43 the digests stood in a table here, one row per version, and every two pull
requests that changed guest contracts conflicted in it (8 of 69 merges from 2026-11-20 to 2026-12-01).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

import agent_guest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guest_version", REPO_ROOT / "scripts" / "guest_version.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCRIPT = _script()
INIT = '"""G."""\n\n__version__ = "0.14.0"\nCONTRACTS_DIGEST = "' + "a" * 64 + '"\n"""Doc."""\n'


def test_the_guest_contracts_follow_references_into_other_files() -> None:
    keys = set(SCRIPT.guest_contracts())
    assert {"contracts/guest/pending-answer.request.json", "contracts/mcp/objects.json"} <= keys
    assert "contracts/common.json#/$defs/uuid" in keys  # a referenced part of a file outside guest/ and mcp/
    assert "contracts/common.json" not in keys  # never the whole file: a new, unused definition changes nothing
    assert not any(key.startswith(("contracts/tools/", "contracts/changes/")) for key in keys)  # never bundled


def test_a_json_pointer_reads_objects_lists_and_escapes() -> None:
    document = {"$defs": {"a/b": [{"c~d": 1}]}}
    assert SCRIPT.part(document, "") is document
    assert SCRIPT.part(document, "/$defs/a~1b/0/c~0d") == 1
    assert list(SCRIPT.refs({"x": [{"$ref": "a.json"}, {"$ref": 3}]})) == ["a.json"]


def test_the_guest_contracts_belong_to_the_guest_version() -> None:
    found = SCRIPT.contracts_digest()
    assert found == agent_guest.CONTRACTS_DIGEST, (
        f"The contracts the guest validates against changed (digest {found}), agent_guest.__version__ is "
        f"{agent_guest.__version__}. A guest of an older golden refuses what its contracts do not allow, so: run "
        "`python scripts/guest_version.py --bump` (the next version with the new digest) and give new fields only to "
        "guests from that version (agent_runner.subagents.guest_features)."
    )


def test_the_version_and_digest_lines_are_read_and_bumped() -> None:
    assert SCRIPT.stored(INIT) == ((0, 14, 0), "a" * 64)
    text = SCRIPT.bumped(INIT, "b" * 64)
    assert SCRIPT.stored(text) == ((0, 15, 0), "b" * 64)
    assert text.endswith('"""Doc."""\n')
    # a file without a digest line gets one after the version
    assert SCRIPT.stored(SCRIPT.bumped('__version__ = "1.2.3"\n', "c" * 64)) == ((1, 3, 0), "c" * 64)
    assert SCRIPT.stored('__version__ = "1.2.3"\n') == ((1, 2, 3), None)
    with pytest.raises(ValueError, match="no __version__ line"):
        SCRIPT.stored("nothing\n")


def test_the_command_checks_and_bumps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    init = tmp_path / "__init__.py"
    init.write_text(INIT, encoding="utf-8")
    assert SCRIPT.main([], init=init) == 1  # the stored digest is not the computed one
    assert "--bump" in capsys.readouterr().out
    assert SCRIPT.main(["--bump"], init=init) == 0
    computed = SCRIPT.contracts_digest()
    assert SCRIPT.stored(init.read_text(encoding="utf-8")) == ((0, 15, 0), computed)
    assert computed in capsys.readouterr().out
    assert SCRIPT.main([], init=init) == 0
