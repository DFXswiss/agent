"""Fixtures of the tests of the Git mirror (`kit`)."""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_gitmirror.service import Service
from tests.platform.gitmirror.kit import Bench, Upstream, settings, until

Start = Callable[..., Bench]


@pytest.fixture
def upstream(tmp_path: Path) -> Upstream:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    return Upstream(tmp_path / "upstream")


@pytest.fixture
def start(tmp_path: Path, upstream: Upstream) -> Iterator[Start]:
    """Start a mirror of the upstream with changed settings; it stops with the test. `fields` replaces values of the
    settings below the bounds an operator may choose."""
    with contextlib.ExitStack() as running:

        def begin(*, synced: bool = True, fields: dict[str, Any] | None = None, **changes: str) -> Bench:
            made = settings(tmp_path / "root", f"file://{upstream.root}", **changes)
            service = Service(replace(made, **(fields or {})))
            service.start()
            running.callback(service.stop)
            bench = Bench(service, upstream)
            if synced:
                until(lambda: all(map(service.store.ready, service.settings.repos)), "the first fetch")
            return bench

        yield begin
