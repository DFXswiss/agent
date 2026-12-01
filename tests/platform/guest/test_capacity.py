"""HOT-42: the API process's connections, handlers and model requests come from the VM, not from a fixed number."""

from __future__ import annotations

import os
import resource
import threading
from dataclasses import replace
from typing import Any

import pytest

from agent_guest import capacity, gateway
from agent_guest import server as server_module
from agent_guest.apisock import ApiClient
from agent_guest.routing import Router


def test_the_bounds_follow_the_vms_memory_and_open_files() -> None:
    # a VM of 8 GiB with plenty of open files: one connection per 8 MiB
    assert capacity.connections(8192, 1 << 20) == 1024
    assert capacity.handlers(1024) == 2048
    assert capacity.model_requests(2048) == 1024
    # twice the memory, twice the connections: no fixed number
    assert capacity.connections(16384, 1 << 20) == 2048
    # the open files bound them (a socket each and one to the control process while waiting)
    assert capacity.connections(8192, 1200) == 600
    # never below the bound before HOT-42
    assert capacity.connections(512, 64) == capacity.CONNECTION_FLOOR
    # the old 64 handlers and 32 model requests are far below what any VM gets now
    smallest = capacity.handlers(capacity.CONNECTION_FLOOR)
    assert smallest > 64
    assert capacity.model_requests(smallest) > 32


def test_the_memory_is_read_from_the_system(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {"SC_PHYS_PAGES": 2 * 1024 * 1024, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(os, "sysconf", lambda name: pages[name])
    assert capacity.memory_mib() == 8192

    def broken(name: str) -> int:
        raise ValueError(name)

    monkeypatch.setattr(os, "sysconf", broken)
    assert capacity.memory_mib() == 0


def test_the_soft_limit_of_open_files_is_raised_to_the_hard_one(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    limits = {"now": (1024, 524288)}
    monkeypatch.setattr(resource, "getrlimit", lambda _kind: limits["now"])
    monkeypatch.setattr(resource, "setrlimit", lambda _kind, wanted: calls.append(wanted))
    assert capacity.raise_open_files() == 524288
    assert calls == [(524288, 524288)]
    # an unlimited hard limit: a large soft one
    limits["now"] = (1024, resource.RLIM_INFINITY)
    assert capacity.raise_open_files() == 1 << 20
    # refused: the soft limit stays
    limits["now"] = (1024, 4096)

    def refuse(_kind: int, _wanted: Any) -> None:
        raise ValueError("refused")

    monkeypatch.setattr(resource, "setrlimit", refuse)
    assert capacity.raise_open_files() == 1024
    # already at the hard limit: nothing to raise
    limits["now"] = (4096, 4096)
    assert capacity.raise_open_files() == 4096
    monkeypatch.setattr(capacity, "memory_mib", lambda: 8192)
    assert capacity.measured() == capacity.connections(8192, 4096)


def test_the_server_and_the_gateway_take_the_measured_bounds(
    monkeypatch: pytest.MonkeyPatch, guest_config: Any, schemas: Any
) -> None:
    monkeypatch.setattr(capacity, "measured", lambda: 300)
    context = server_module.ApiContext(config=guest_config, schemas=schemas, control=ApiClient("/x"))
    server = server_module.ApiHttpServer(replace(guest_config, api_port=0), Router([]), context)
    try:
        assert (server.connections, server.handlers) == (300, 600)
    finally:
        server.server_close()
    found = gateway.Gateway(ApiClient("/x"))
    assert _free(found._slots) == 300
    monkeypatch.setattr(gateway, "MAX_MODEL_REQUESTS", 3)
    assert _free(gateway.Gateway(ApiClient("/x"))._slots) == 3


def _free(slots: threading.BoundedSemaphore) -> int:
    taken = 0
    while slots.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        slots.release()
    return taken
