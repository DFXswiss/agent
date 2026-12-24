"""The size of a VM in the requests of a session: a work VM has exactly 1 CPU core (owner decision of 2026-12-22,
KONZEPT E-97, ADR-2054; the owner's rules of 2026-12-14, ADR-1085), a test VM any size of the class tables.

The work VMs a session asks for here - the task and session VMs of ``workvm.request``, ``workvm_exec`` and
``workvm_browse`` - have exactly 1 core, 2 GiB RAM and 15 GiB disk, in the owner's words: "es sollen nur 1 core arbeits
vm erlaubt sein, grössere arbeits vm dürfen gar nicht angeboten werden". The guest offers and takes no other size for
them (``SIZES``, the work-VM view ``work_vm.cpus`` of the catalogue): ``cpus`` stays an input only for compatibility
with sessions that name it, with the one value 1. The test VM of ``test.run`` was counted among them by a wrong reading
of the owner's words, corrected on 2026-12-24 ("test vm sollen beliegib viele kerne haben dürfen"): it takes every size
of the class tables (``TEST_SIZES``), 1 core when none is named.
The size names ``standard``, ``large`` and ``xlarge`` are gone from every input. The guest checks what it can see before
it forwards a call, so the session gets the one error ``vm_size_invalid`` with the fixed sentence (``SENTENCE``, the
work-VM sentence ``work_vm.message`` of the catalogue; ``TEST_SENTENCE``, which names every size of
the class tables, for ``test.run``) and one short reason at once:

- ``size`` named at all: ``size names are gone: <name>``;
- ``cpus`` that is no size on offer (a boolean is no integer): ``cores not offered: <v>``.

A missing ``cpus`` is not refused at all: the runner reads the resource declaration of the command's script, which the
guest does not see; the hub's cap of the work VMs judges it (ADR-1836, ADR-2054). The checked calls are the
operations ``workvm.request`` and ``test.run`` (``request_operation``) and the tools ``workvm_exec`` and
``workvm_browse`` (``mcp.McpServer.call``, before the input schema, so a wrong size never reads as ``params_invalid``).
The session VM of a workgroup and the VM of a CI check are no work VMs and are not sized here.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

# The values of the package catalogue `contracts/vm/packages.json` (the single source), kept equal to it by
# `tests/platform/guest/mcp_tools/test_vmsize.py` (the vector pattern of `contracts/tasks/agent-name.json`).
CODE = "vm_size_invalid"
MIN_CPUS = 1
MAX_CPUS = 1
SIZES = frozenset({1})
"""The sizes a work VM is offered in (``work_vm.cpus`` of the catalogue, ADR-2054): 1 core only."""
TEST_SIZES = frozenset({1, 2, 4, 8, 12, 16})
"""The sizes the test VM of ``test.run`` takes: every size of a class table (``common.json#/$defs/vm_cpus``); whether a
device gives one is judged by the runner and the hub, never here."""
MIB_PER_CPU = 2048
SENTENCE = (
    "A work VM has exactly 1 CPU core, 2 GiB RAM and 15 GiB disk"
    " (owner decision of 2026-12-22, KONZEPT E-97, ADR-2054)."
)
"""The fixed sentence of ``vm_size_invalid`` of a work VM: ``work_vm.message`` of the catalogue, word for word."""
TEST_SENTENCE = (
    "A test VM has 1, 2, 4, 8, 12 or 16 CPU cores, as the class of its device offers them; RAM and disk follow from the"
    " cores."
)
"""The fixed sentence of ``vm_size_invalid`` of a ``test.run``: it names every size of ``TEST_SIZES`` (``message`` of
the catalogue names only those of the class sold, without 16)."""
TEST_RUN = "test.run"
SIZED_OPERATIONS = frozenset({"workvm.request", TEST_RUN})
SIZED_TOOLS = frozenset({"workvm_exec", "workvm_browse"})
MAX_VALUE_CHARS = 40
"""Characters of a refused value the reason repeats (a longer one is cut with an ellipsis)."""


def message(reason: str, sentence: str = SENTENCE) -> str:
    """The message of ``vm_size_invalid``: the fixed sentence, then the reason."""
    return f"{sentence} {reason}"


def shown(value: object) -> str:
    """A refused value as the reason names it: a string as it is, anything else as JSON; at most ``MAX_VALUE_CHARS``."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True, default=str)
    return text if len(text) <= MAX_VALUE_CHARS else text[: MAX_VALUE_CHARS - 3] + "..."


def valid_cpus(value: object, sizes: frozenset[int] = SIZES) -> bool:
    return type(value) is int and value in sizes


def reason(arguments: Mapping[str, object], sizes: frozenset[int] = SIZES) -> str | None:
    """Why the size in ``arguments`` is refused (module docstring), else None."""
    if "size" in arguments:
        return f"size names are gone: {shown(arguments['size'])}"
    if "cpus" in arguments and not valid_cpus(arguments["cpus"], sizes):
        return f"cores not offered: {shown(arguments['cpus'])}"
    return None


def operation_error(kind: str, params: Mapping[str, object]) -> dict[str, str] | None:
    """The error ``vm_size_invalid`` of a ``workvm.request`` or ``test.run`` with a refused size, else None."""
    if kind not in SIZED_OPERATIONS:
        return None
    sizes, sentence = (TEST_SIZES, TEST_SENTENCE) if kind == TEST_RUN else (SIZES, SENTENCE)
    found = reason(params, sizes)
    return None if found is None else {"code": CODE, "message": message(found, sentence)}


def tool_refusal(tool: str, arguments: object) -> str | None:
    """The message of ``vm_size_invalid`` for a call of ``workvm_exec`` or ``workvm_browse`` with a refused size."""
    if tool not in SIZED_TOOLS or not isinstance(arguments, dict):
        return None
    found = reason(arguments)
    return None if found is None else message(found)
