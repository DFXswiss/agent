"""The argument rules of the platform browser tools (docs/platform/spec/13-work-vm.md section 13.4) and of the steps of
a person's tool (section 13.4a, ADR-5285), without the store or a VM: `workvm.journal` checks the calls of a session
with them, `workvm.requests` the steps it receives, and `agent_platform.operate` the same steps before it sends one."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.jsontext import storable

_REL_RE = re.compile(r"^[^/\x00-\x1f\x7f][^\x00-\x1f\x7f]*$")
_URL_RE = re.compile(r"^https?://[^\x00-\x20\x7f]+$")
_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{64,32768}")
SEALED = "A" * 64
"""Stands for a sealed `secret` when a step is checked before there is one."""
OPEN, CLOSE, KEY = "open", "close", "key"


def is_text(value: object, low: int, high: int) -> bool:
    return isinstance(value, str) and low <= len(value) <= high


def is_integer(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def is_rel_path(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 4096 and _REL_RE.fullmatch(value) is not None


def _strings(low: int, high: int, length: int) -> Callable[[object], bool]:
    return lambda value: (
        isinstance(value, list) and low <= len(value) <= high and all(is_text(item, 0, length) for item in value)
    )


def _paths(value: object) -> bool:
    return isinstance(value, list) and 1 <= len(value) <= 16 and all(is_rel_path(item) for item in value)


def is_url(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 4096 and _URL_RE.fullmatch(value) is not None


def _flag(value: object) -> bool:
    return isinstance(value, bool)


def _target(value: object) -> bool:
    return is_text(value, 1, 1024)


def _browser(fields: Mapping[str, Callable[[object], bool]], required: frozenset[str] = frozenset()) -> Any:
    """A browser tool's rules: its own fields and `snapshot` (section 13.4)."""
    return ({**fields, "snapshot": _flag}, required)


BROWSER_RULES: Mapping[str, tuple[Mapping[str, Callable[[object], bool]], frozenset[str]]] = {
    "browser_navigate": _browser(
        {
            "url": is_url,
            "history": lambda v: v in ("back", "forward", "reload"),
            "query": lambda v: is_text(v, 1, 512),
            "wait_until": lambda v: v in ("load", "domcontentloaded", "networkidle"),
        }
    ),
    "browser_snapshot": ({}, frozenset()),
    "browser_click": _browser(
        {
            "target": _target,
            "x": lambda v: is_integer(v, 0, 1279),
            "y": lambda v: is_integer(v, 0, 799),
            "double": _flag,
            "button": lambda v: v in ("left", "right", "middle"),
        }
    ),
    "browser_hover": _browser({"target": _target}, frozenset({"target"})),
    "browser_type": _browser(
        {"target": _target, "text": lambda v: is_text(v, 0, 65536), "submit": _flag, "clear": _flag},
        frozenset({"target", "text"}),
    ),
    "browser_select": _browser({"target": _target, "values": _strings(1, 64, 1024)}, frozenset({"target", "values"})),
    "browser_press": _browser({"key": lambda v: is_text(v, 1, 64)}, frozenset({"key"})),
    "browser_scroll": _browser({"target": _target, "dy": lambda v: is_integer(v, -100000, 100000)}),
    "browser_wait": _browser(
        {
            "text": lambda v: is_text(v, 1, 1024),
            "gone": lambda v: is_text(v, 1, 1024),
            "url": lambda v: is_text(v, 1, 4096),
            "ms": lambda v: is_integer(v, 0, 20000),
            "timeout_ms": lambda v: is_integer(v, 0, 20000),
        }
    ),
    "browser_evaluate": _browser({"expression": lambda v: is_text(v, 1, 65536)}, frozenset({"expression"})),
    "browser_upload": _browser({"target": _target, "paths": _paths}, frozenset({"target", "paths"})),
    "browser_dialog": _browser(
        {"action": lambda v: v in ("accept", "dismiss"), "text": lambda v: is_text(v, 0, 4096)}, frozenset({"action"})
    ),
    "browser_tabs": _browser(
        {
            "action": lambda v: v in ("list", "new", "select", "close"),
            "index": lambda v: is_integer(v, 0, 63),
            "url": is_url,
        },
        frozenset({"action"}),
    ),
    "browser_download": _browser({"target": _target, "url": is_url, "path": is_rel_path}),
    "browser_screenshot": _browser({"path": is_rel_path, "full_page": _flag}),
}
"""Argument rules of the platform browser tools (`contracts/mcp/objects.json#/$defs/input_browser_*`, section 13.4;
a test compares the key sets)."""


def _one_of(arguments: Mapping[str, Any], *names: str) -> int:
    return sum(1 for name in names if name in arguments)


COMBINED: Mapping[str, Callable[[Mapping[str, Any]], bool]] = {
    "browser_navigate": lambda a: _one_of(a, "url", "history", "query") == 1,
    "browser_click": lambda a: ("target" in a) != ("x" in a or "y" in a) and ("x" in a) == ("y" in a),
    "browser_wait": lambda a: _one_of(a, "text", "gone", "url", "ms") >= 1,
    "browser_download": lambda a: _one_of(a, "target", "url") == 1,
}
"""Rules across the arguments of a tool (exactly one of, at least one of; section 13.4)."""


def arguments_valid(tool: str, arguments: Mapping[str, Any], rules: Mapping[str, Any]) -> bool:
    """Whether `arguments` are valid for the known `tool` of `rules` (also for a person's tool, `workvm.requests`)."""
    fields, required = rules[tool]
    return (
        required <= set(arguments) <= set(fields)
        and all(fields[name](value) for name, value in arguments.items())
        and (tool not in COMBINED or COMBINED[tool](arguments))
    )


def _idle(value: object) -> bool:
    return type(value) is int and 60 <= value <= 3600


def _secret(value: object) -> bool:
    return isinstance(value, str) and _SECRET_RE.fullmatch(value) is not None


_TYPE_FIELDS = BROWSER_RULES["browser_type"][0]
OPERATE_RULES: Mapping[str, Any] = {
    **BROWSER_RULES,
    "browser_type": ({**_TYPE_FIELDS, "secret": _secret}, frozenset({"target"})),
    OPEN: ({"url": is_url, "idle_seconds": _idle}, frozenset()),
    CLOSE: ({}, frozenset()),
    KEY: ({}, frozenset()),
}
"""The steps of a person's tool: the tools of a session with their rules, the sealed `secret` of `browser_type`, and the
opening, the closing and the key of the browser."""


def step_valid(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Whether a step of a person's tool is valid: a known `tool` whose arguments follow its rules; `browser_type` takes
    either a `text` or a sealed `secret`."""
    return (
        tool in OPERATE_RULES
        and storable(dict(arguments))
        and arguments_valid(tool, arguments, OPERATE_RULES)
        and (tool != "browser_type" or ("text" in arguments) != ("secret" in arguments))
    )
