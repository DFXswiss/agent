"""The hub a call of `lines.py` finds: the scene of the contexts suites with one session, its clients by role and the
values a line may name. `states.py` adds what an endpoint answers about."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import pytest

from agent_hub.crypto.encoding import format_time
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.operations.support import Ops

NAME = re.compile(r"\{(\w+)(?::path)?\}")


class Stage:
    """The hub of one call: its clients by role and the values its line may name."""

    def __init__(self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.checkpoints = checkpoints
        self.outbox = checkpoints.outbox
        self.hub, self.scene, self.fleet = self.outbox.hub, self.outbox.scene, self.outbox.fleet
        self.world = self.scene.world
        self.ops = Ops(self.outbox, self.fleet)
        task, session = self.outbox.session()
        self.clients: dict[str, Any] = {
            "anon": self.hub.anon,
            "root": self.hub.root,
            "admin": self.scene.admin.browser,
            "writer": self.scene.writer.browser,
            "reader": self.scene.reader.browser,
            "device": self.fleet.client(self.outbox.device),
        }
        self.values: dict[str, Any] = {
            "org": self.scene.org,
            "wg": self.scene.wg,
            "task": task,
            "session": session,
            "user": self.scene.writer.id,
            "since": format_time(self.hub.clock() - timedelta(minutes=10)),
        }

    def fill(self, value: Any) -> Any:
        """`value` with every `{name}` of its texts replaced; a text that is one name alone becomes the value itself."""
        if isinstance(value, str):
            alone = NAME.fullmatch(value)
            if alone:
                return self.values[alone[1]]
            return NAME.sub(lambda found: str(self.values[found[1]]), value)
        if isinstance(value, Mapping):
            return {key: self.fill(item) for key, item in value.items()}
        return [self.fill(item) for item in value] if isinstance(value, list) else value

    def address(self, path: str, given: Mapping[str, str], default: str | None = None) -> str:
        """The address of the route `path`; a parameter without a value takes `default` or fails."""

        def segment(found: re.Match[str]) -> str:
            name = found[1]
            text = self.fill(given[name]) if name in given else self.values.get(name, default)
            assert text is not None, f"no value for the path parameter {name}"
            return quote(str(text), safe="/" if ":path" in found[0] else "")

        return NAME.sub(segment, path)

    def core_org(self) -> None:
        """The scene's organization owns the core repositories."""
        state = self.hub.app.state
        state.hub = replace(state.hub, config=replace(state.hub.config, core_repos_org=self.scene.org))
