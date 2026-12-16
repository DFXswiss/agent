"""The size of a VM in the requests of a session: a number of CPU cores (owner rules of 2026-12-14, ADR-1085).

A VM has N cores, N a size of the table of its device's class (``SIZES``, every class's sizes): RAM and disk follow
from that row of the table.
The only size input is the integer ``cpus``; the size names ``standard``, ``large`` and ``xlarge`` are gone from every
input. The guest checks what it can see before it forwards a call, so the session gets the one error
``vm_size_invalid`` with the fixed sentence ``SENTENCE`` and one short reason at once:

- ``size`` named at all: ``size names are gone: <name>``;
- ``cpus`` that is no size on offer (a boolean is no integer): ``cores not offered: <v>``.

A missing ``cpus`` is not refused at all: the runner reads the resource declaration of the command's script, which the
guest does not see, and a request or implicit start without both gets 1 core, the default the hub names (KONZEPT E-84
point 2, owner decision of 2026-12-15). The checked calls are the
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
MAX_CPUS = 16
SIZES = frozenset({1, 2, 4, 8, 12, 16})
"""The sizes of every class's table in cores (``classes.*.sizes`` of the catalogue, ADR-1085 D15): only these are
taken here; whether the device's class offers one (12 only on M6, 16 only on M5) the runner decides."""
MIB_PER_CPU = 2048
SENTENCE = (
    "A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8, 8/16 or 12/24 (cores/GiB)."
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
