"""What a hub process keeps in memory, found in the modules themselves, so that a restart in a trial forgets all of it.

`Memory` imports every module of `PACKAGES` and keeps the content of each list, mapping, set, queue and object of the
hub's own classes a module holds, also inside another one, and the plain attributes of its classes. `restore` puts that
content back into the same objects and empties the caches of functions. A module that starts to keep something new is
covered without a change here; what `Memory` cannot take back is named by `unheld` and fails a test of the trial.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import queue
import weakref
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Executor
from enum import Enum
from pathlib import Path
from threading import local as thread_state
from types import FunctionType, ModuleType
from typing import Any

PACKAGES = (
    "agent_hub.automerge",
    "agent_hub.autofix",
    "agent_hub.cistart",
    "agent_hub.coordinator",
    "agent_hub.deliveryledger",
    "agent_hub.dfx_app",
    "agent_hub.earlystop",
    "agent_hub.failover",
    "agent_hub.github_access",
    "agent_hub.mergepolicy",
    "agent_hub.merging",
    "agent_hub.movedtarget",
    "agent_hub.notices",
    "agent_hub.openpulls",
    "agent_hub.prflow",
    "agent_hub.pulls",
    "agent_hub.records",
    "agent_hub.scheduler",
    "agent_hub.sessions",
    "agent_hub.supervision",
)
"""The packages and modules whose jobs and routes a trial runs."""
LOST = (queue.SimpleQueue, queue.Queue, thread_state, weakref.WeakKeyDictionary, weakref.WeakValueDictionary)
"""Holders `Memory` cannot put back (`unheld`), but for those of `REGISTRIES`."""
REGISTRIES = ("agent_hub.pulls.github_app._KEPT",)
"""Weak registries by value that `restore` puts back as they were: an ETag cache of a client from before the restart
stays listed while anything still refers to it, and one a module makes at its import (`hubfacts.SETTLED`) is listed in
every new process."""
_PLAIN = (FunctionType, classmethod, staticmethod, property, type)


def modules(packages: Iterable[str] = PACKAGES) -> Iterator[ModuleType]:
    """Every module of the packages, imported."""
    for name in packages:
        found = importlib.import_module(name)
        yield found
        for item in pkgutil.walk_packages(getattr(found, "__path__", ()), f"{name}."):
            if not item.name.endswith("__main__"):
                yield importlib.import_module(item.name)


def _owned(value: object) -> bool:
    """Whether `value` is an object of a class of the hub that keeps attributes."""
    if isinstance(value, (type, Enum, ModuleType)) or not type(value).__module__.startswith("agent_hub."):
        return False
    return hasattr(value, "__dict__") or bool(_slots(value))


def _slots(value: object) -> list[str]:
    names = [name for kind in type(value).__mro__ for name in _names(kind.__dict__.get("__slots__", ()))]
    return [name for name in names if not name.startswith("__") and hasattr(value, name)]


def _names(slots: Any) -> tuple[str, ...]:
    return (slots,) if isinstance(slots, str) else tuple(slots)


def _attributes(kind: type) -> dict[str, Any]:
    """The plain attributes of a class: no method, no descriptor, nothing of Python's own."""
    return {
        name: value
        for name, value in vars(kind).items()
        if not name.startswith("__") and not isinstance(value, _PLAIN) and not hasattr(type(value), "__get__")
    }


class Memory:
    """The memory of the hub's modules as it is now (module docstring)."""

    def __init__(self, packages: Iterable[str] = PACKAGES) -> None:
        self.names: set[str] = set()
        """Each module-level name whose content is kept."""
        self._held: dict[int, tuple[Any, Any]] = {}
        self._classes: list[tuple[type, dict[str, Any]]] = []
        self._caches: list[Any] = []
        for module in list(modules(packages)):
            for name, value in list(vars(module).items()):
                if name.startswith("__"):
                    continue
                if isinstance(value, type):
                    if value.__module__ == module.__name__ and not issubclass(value, Enum):
                        self._class(value)
                elif hasattr(value, "cache_clear"):
                    self._caches.append(value)
                elif f"{module.__name__}.{name}" in REGISTRIES:
                    self._held[id(value)] = (value, list(value.items()))
                    self.names.add(f"{module.__name__}.{name}")
                elif self._keep(value):
                    self.names.add(f"{module.__name__}.{name}")

    def _class(self, kind: type) -> None:
        if hasattr(kind, "__pydantic_fields__"):
            return
        found = _attributes(kind)
        if found:
            self._classes.append((kind, found))
            for value in found.values():
                self._keep(value)

    def _keep(self, value: Any) -> bool:
        """Keep the content of `value` and of what it holds; False for a value that has none to change."""
        if id(value) in self._held:
            return True
        inner: list[Any]
        if isinstance(value, dict):
            content: Any = list(value.items())
            inner = list(value.values())
        elif isinstance(value, (list, deque, set)):
            content = inner = list(value)
        elif _owned(value):
            content = {**getattr(value, "__dict__", {}), **{name: getattr(value, name) for name in _slots(value)}}
            inner = list(content.values())
        else:
            return False
        self._held[id(value)] = (value, content)
        for one in inner:
            self._keep(one)
        return True

    def restore(self) -> None:
        """Every held object as it was when this memory was made."""
        for value, content in self._held.values():
            if isinstance(value, (dict, weakref.WeakValueDictionary)):
                value.clear()
                for key, one in content:
                    value[key] = one
            elif isinstance(value, set):
                value.clear()
                value.update(content)
            elif isinstance(value, (list, deque)):
                value.clear()
                value.extend(content)
            else:
                _refill(value, content)
        for kind, attributes in self._classes:
            for name, one in attributes.items():
                if vars(kind).get(name) is not one:
                    setattr(kind, name, one)
        for cache in self._caches:
            cache.cache_clear()


def _refill(value: Any, content: dict[str, Any]) -> None:
    """The attributes of an object as they were; also of a frozen one, whose lists may have grown."""
    slots = _slots(value)
    for name in slots:
        if name in content:
            object.__setattr__(value, name, content[name])
        else:
            object.__delattr__(value, name)
    held = getattr(value, "__dict__", None)
    if held is not None:
        own = {name: one for name, one in content.items() if name not in slots}
        held.clear()
        held.update(own)


STATELESS = ("agent_hub.scheduler.signals._placer", "agent_hub.scheduler.signals._writer")
"""The threads of the scheduler's work after a request: the end of a hub waits for them (`HubProcess._stop`), and they
hold nothing between two pieces of work."""


def unheld(packages: Iterable[str] = PACKAGES) -> list[str]:
    """What a module of the packages keeps and `Memory` does not put back: a holder of `LOST`, an executor of a module,
    and a name a function binds anew with `global`."""
    found = []
    for module in modules(packages):
        for name, value in vars(module).items():
            if isinstance(value, (*LOST, Executor)):
                found.append(f"{module.__name__}.{name}")
        source = inspect.getsourcefile(module)
        if source is not None:
            tree = ast.parse(Path(source).read_text(encoding="utf-8"))
            found += [
                f"{module.__name__}.{name} (global)"
                for node in ast.walk(tree)
                if isinstance(node, ast.Global)
                for name in node.names
            ]
    return sorted(set(found) - {*STATELESS, *REGISTRIES})
