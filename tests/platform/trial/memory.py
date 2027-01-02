"""What a hub process keeps in memory, found in the modules themselves, so that a restart in a trial forgets all of it.

`Memory` takes every module of the hub (`modules`) and keeps the content of each list, mapping, set, queue and object of
the hub's own classes a module holds, also inside another one or a tuple, the plain attributes of its classes and the
names its functions bind anew with `global`. `restore` waits for the threads of the modules, puts that content back into
the same objects and empties the caches of functions. A module that starts to keep something new is covered without a
change here; what `Memory` cannot take back and `EXCEPT` does not name with its reason, `unheld` lists, which fails a
test of the trial.

Two kinds stay outside: a `ContextVar`, whose value belongs to the context of one request or pass and ends with it, and
what only a function's closure holds.
"""

from __future__ import annotations

import importlib
import inspect
import itertools
import pkgutil
import queue
import re
import sys
import threading
import weakref
from collections import deque
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from threading import local as thread_state
from types import FunctionType, MappingProxyType, ModuleType
from typing import Any

import agent_hub

ROOTS = ("agent_hub", "agent_core")
"""The packages whose modules make up the memory of a hub process."""
_COUNTER = "a counter that only grows: the hub compares its numbers with each other and stores none"
EXCEPT: Mapping[str, str] = {
    "agent_hub.http.timing": "the measurement of the trial, which goes on over every restart",
    "agent_hub.automerge.hubdecide._TURNS": _COUNTER,
    "agent_hub.automerge.hubfacts._BUILDS": _COUNTER,
    "agent_hub.capacity.later._turns": _COUNTER,
    "agent_hub.measuring.standstill._GENERATIONS": _COUNTER,
    "agent_hub.notifications.signals._running": "set only while a thread runs a piece, whose end a restart waits for",
    "agent_hub.repo_names._READS": _COUNTER,
    "agent_hub.subscriptions.shared._STAMPS": _COUNTER,
}
"""The modules and names a restart leaves as they are, each with its reason."""
LOST = (queue.SimpleQueue, queue.Queue, thread_state, threading.Thread, itertools.count)
"""Holders `Memory` cannot put back (`unheld`)."""
SETTLES = 30.0
"""The real seconds the threads of the modules have to end their work before a restart; a longer one fails it."""
_PLAIN = (FunctionType, classmethod, staticmethod, property, type)
_WEAK = (weakref.WeakKeyDictionary, weakref.WeakValueDictionary)
_GLOBAL = re.compile(r"^[ \t]+global[ \t]+(\w+(?:[ \t]*,[ \t]*\w+)*)[ \t]*(?:#.*)?$", re.MULTILINE)


def modules() -> list[ModuleType]:
    """Every module of the hub, imported, and each one of `ROOTS` those load, without the exceptions."""
    for item in pkgutil.walk_packages(agent_hub.__path__, f"{agent_hub.__name__}."):
        if not item.name.endswith("__main__"):
            importlib.import_module(item.name)
    names = sorted(name for name in sys.modules if name.partition(".")[0] in ROOTS)
    return [sys.modules[name] for name in names if name not in EXCEPT and not name.endswith("__main__")]


def _owned(value: object) -> bool:
    """Whether `value` is an object of a class of the hub that keeps attributes."""
    if isinstance(value, (type, Enum, ModuleType)) or type(value).__module__.partition(".")[0] not in ROOTS:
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


def _bound(module: ModuleType) -> list[str]:
    """The names of the module its functions bind anew with `global`."""
    source = inspect.getsourcefile(module)
    if source is None:
        return []
    found = _GLOBAL.findall(Path(source).read_text(encoding="utf-8"))
    names = {name.strip() for line in found for name in line.split(",")}
    return sorted(names & vars(module).keys())


class Memory:
    """The memory of the hub's modules as it is now (module docstring)."""

    def __init__(self, found: Iterable[ModuleType] | None = None) -> None:
        self.names: set[str] = set()
        """Each module-level name whose content is kept."""
        self.lost: set[str] = set()
        """Each module-level name that holds something `restore` cannot put back."""
        self._seen: dict[int, tuple[Any, bool]] = {}
        """Every value looked at, which keeps it alive and its `id` its own, and whether it has content to put back."""
        self._held: list[tuple[Any, Any]] = []
        self._classes: list[tuple[type, dict[str, Any]]] = []
        self._globals: list[tuple[ModuleType, str, Any]] = []
        self._caches: list[Any] = []
        self._threads: list[ThreadPoolExecutor] = []
        for module in modules() if found is None else found:
            self._module(module)

    def _module(self, module: ModuleType) -> None:
        for name in _bound(module):
            self._globals.append((module, name, vars(module)[name]))
            self.names.add(f"{module.__name__}.{name}")
        for name, value in list(vars(module).items()):
            path = f"{module.__name__}.{name}"
            if name.startswith("__") or path in EXCEPT:
                continue
            if isinstance(value, type):
                if value.__module__ == module.__name__ and not issubclass(value, Enum):
                    self._class(value, path)
            elif hasattr(value, "cache_clear"):
                self._caches.append(value)
            elif self._keep(value, path):
                self.names.add(path)

    def _class(self, kind: type, path: str) -> None:
        for value in vars(kind).values():
            cached = getattr(value, "__func__", value)  # a class method or a static one around the cache
            if hasattr(cached, "cache_clear"):
                self._caches.append(cached)
        if hasattr(kind, "__pydantic_fields__"):
            return
        found = _attributes(kind)
        if found:
            self._classes.append((kind, found))
            for value in found.values():
                self._keep(value, path)

    def _keep(self, value: Any, path: str) -> bool:
        """Keep the content of `value` and of what it holds; False when nothing of it can change."""
        if id(value) in self._seen:
            return self._seen[id(value)][1]
        content: Any = None
        if isinstance(value, (dict, *_WEAK)):
            content = list(value.items())
            inner = [one for pair in content for one in pair]
        elif isinstance(value, (list, deque, set)):
            content = inner = list(value)
        elif _owned(value):
            content = {**getattr(value, "__dict__", {}), **{name: getattr(value, name) for name in _slots(value)}}
            inner = list(content.values())
        elif isinstance(value, MappingProxyType):
            inner = [one for pair in value.items() for one in pair]
        elif isinstance(value, (tuple, frozenset)):
            inner = list(value)
        else:
            self._other(value, path)
            return False
        self._seen[id(value)] = (value, True)
        if content is not None:
            self._held.append((value, content))
        within = [self._keep(one, path) for one in inner]
        self._seen[id(value)] = (value, content is not None or any(within))
        return self._seen[id(value)][1]

    def _other(self, value: Any, path: str) -> None:
        """A value without content of its own: a pool of threads is waited for, a holder of `LOST` is named."""
        if isinstance(value, ThreadPoolExecutor):
            if all(value is not one for one in self._threads):
                self._threads.append(value)
        elif isinstance(value, LOST):
            self.lost.add(path)

    def settle(self) -> None:
        """Wait until the threads of the modules have done all their work: each pool gets as many pieces as it has
        threads, and these end only once all of them run."""
        for pool in self._threads:
            size = pool._max_workers
            together = threading.Barrier(size)
            for done in [pool.submit(together.wait, SETTLES) for _ in range(size)]:
                done.result()

    def restore(self) -> None:
        """Every held object as it was when this memory was made."""
        self.settle()
        for value, content in self._held:
            if isinstance(value, (dict, *_WEAK)):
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
        for module, name, one in self._globals:
            setattr(module, name, one)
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


def unheld() -> list[str]:
    """The names of the hub's modules that hold what a restart cannot take back, but for `EXCEPT`."""
    return sorted(Memory().lost)
