"""The core pull reader's client on the one GitHub App of DFX Agent, bound to the organization's scope (ADR-1778).

`ScopedReaderApp` is `reader_app.ReaderApp` (ADR-1759 section 7) with the scope predicate the reader App's client
takes (`pulls.github_app.GitHubApp(scope=...)`): a GraphQL query whose variables `owner` and `name`, or a REST path
`/repos/{owner}/{name}/...`, lie outside the scope of the installation the organization chose - what that installation
reaches as GitHub reports it, intersected with what the organization lists (`agent_hub.github_access.Scope`) - is
refused `not_found (404)` before the provider is asked for a token, exactly as the reader App's client refuses it. So
the reader, the facts of auto-merge, the coordinator, the glance and the central builds read the same scope whichever
App the hub reads with. Everything else is `ReaderApp`'s, unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_hub.dfx_app.provider import DfxAppProvider
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.github_access import repo_of_path, repo_of_variables
from agent_hub.pulls.github_app import GraphQLAnswer, RestAnswer


class ScopedReaderApp(ReaderApp):
    """`ReaderApp` refusing every read outside `scope` before a token (module docstring)."""

    def __init__(self, provider: DfxAppProvider, scope: Callable[[str], bool], **kwargs: Any) -> None:
        super().__init__(provider, **kwargs)
        self._scope = scope

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        self._scoped(repo_of_variables(variables))
        return await super().graphql(query, variables)

    async def rest(self, path: str, params: Mapping[str, str | int] | None = None, *, keep: bool = True) -> RestAnswer:
        self._scoped(repo_of_path(path))
        return await super().rest(path, params, keep=keep)

    async def actions_enabled(self, repo: str) -> bool:
        self._scoped(repo)
        return await super().actions_enabled(repo)
