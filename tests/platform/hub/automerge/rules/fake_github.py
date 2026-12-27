"""A double of the device's GitHub client for the parity tests of the hub's rules (`agent_hub.automerge.rules`): it
answers the reads the device's originals make from fixed data, so the original and the hub's copy judge the same
answers of GitHub."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache
from tests.platform.runner.github.run10_kit import NoGit


@dataclass
class Answer:
    data: Any
    status: int = 200


def contents(raw: bytes) -> dict[str, Any]:
    """A `GET …/contents/{path}` answer of `raw`."""
    return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}


@dataclass
class FakeGitHub(NoGit):
    """`request` answers `answers[path]` (a missing path is `not_found`, an exception is raised); `items` answers
    `lists[path]` (with `filter=all` of the check runs from `lists[path + "?all"]` when given)."""

    answers: dict[str, Any] = field(default_factory=dict)
    lists: dict[str, list[Any]] = field(default_factory=dict)
    cache_key: str = "parity"
    cache: ResponseCache = field(default_factory=ResponseCache)
    """What the device keeps of missing files (`agent_runner.github.absent`), new with every double."""

    async def request(self, method: str, path: str, **_: Any) -> Answer:
        if path not in self.answers:
            raise GitHubError("not_found")
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return Answer(found)

    async def items(
        self, path: str, *, key: str | None = None, max_pages: int = 100, query: dict[str, str] | None = None
    ) -> list[Any]:
        if query and query.get("filter") == "all" and path + "?all" in self.lists:
            return list(self.lists[path + "?all"])
        return list(self.lists.get(path, []))
