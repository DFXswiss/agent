"""The size of a VM in the requests of a session: packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (owner rules of
2026-12-14).

A VM is N packages, N one of the sizes on offer (``SIZES``): N CPU cores with the RAM and disk of its device class.
The only size input is the integer ``cpus``; the size names ``standard``, ``large`` and ``xlarge`` are gone from every
input. The guest checks what it can see before it forwards a call, so the session gets the one error
``vm_size_invalid`` with the fixed sentence ``SENTENCE`` and one short reason at once:

- ``size`` named at all: ``size names are gone: <name>``;
- ``cpus`` that is no size on offer (a boolean is no integer): ``cores not offered: <v>``.

A missing ``cpus`` is not refused here: the runner reads the resource declaration of the command's script, which the
guest does not see, and refuses an implicit start without both (``cores missing``). The checked calls are the
operations ``workvm.request`` and ``test.run`` (``request_operation``) and the tools ``workvm_exec`` and
``workvm_browse`` (``mcp.McpServer.call``, before the input schema, so a wrong size never reads as ``params_invalid``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping

# The values of the package catalogue `contracts/vm/packages.json` (the single source), kept equal to it by
# `tests/platform/guest/mcp_tools/test_vmsize.py` (the vector pattern of `contracts/tasks/agent-name.json`).
CODE = "vm_size_invalid"
MIN_CPUS = 1
MAX_CPUS = 12
SIZES = frozenset({1, 2, 4, 8, 12})
"""The sizes on offer in cores (``sizes`` of the catalogue, owner decision of 2026-12-14): only these are taken."""
MIB_PER_CPU = 2048
SENTENCE = (
    "A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8 or 8/16 (cores/GiB), and 12 "
    "cores get all the VM memory of the device."
)
"""The fixed sentence of ``vm_size_invalid``: ``message`` of the catalogue, word for word."""
SIZED_OPERATIONS = frozenset({"workvm.request", "test.run"})
SIZED_TOOLS = frozenset({"workvm_exec", "workvm_browse"})
MAX_VALUE_CHARS = 40
"""Characters of a refused value the reason repeats (a longer one is cut with an ellipsis)."""


def message(reason: str) -> str:
    """The message of ``vm_size_invalid``: the fixed sentence, then the reason."""
    return f"{SENTENCE} {reason}"


def shown(value: object) -> str:
    """A refused value as the reason names it: a string as it is, anything else as JSON; at most ``MAX_VALUE_CHARS``."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True, default=str)
    return text if len(text) <= MAX_VALUE_CHARS else text[: MAX_VALUE_CHARS - 3] + "..."


def valid_cpus(value: object) -> bool:
    return type(value) is int and value in SIZES


def reason(arguments: Mapping[str, object]) -> str | None:
    """Why the size in ``arguments`` is refused (module docstring), else None."""
    if "size" in arguments:
        return f"size names are gone: {shown(arguments['size'])}"
    if "cpus" in arguments and not valid_cpus(arguments["cpus"]):
        return f"cores not offered: {shown(arguments['cpus'])}"
    return None


def operation_error(kind: str, params: Mapping[str, object]) -> dict[str, str] | None:
    """The error ``vm_size_invalid`` of a ``workvm.request`` or ``test.run`` with a refused size, else None."""
    if kind not in SIZED_OPERATIONS:
        return None
    found = reason(params)
    return None if found is None else {"code": CODE, "message": message(found)}


def tool_refusal(tool: str, arguments: object) -> str | None:
    """The message of ``vm_size_invalid`` for a call of ``workvm_exec`` or ``workvm_browse`` with a refused size."""
    if tool not in SIZED_TOOLS or not isinstance(arguments, dict):
        return None
    found = reason(arguments)
    return None if found is None else message(found)
