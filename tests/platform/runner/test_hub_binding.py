"""A device acts on GitHub only for the hub it is enrolled to (ADR-1778, `agent_runner.hub_binding`).

The runner decides no access of its own; it refuses only when its own configuration is wrong: identity enrolled to a
hub of one environment, configuration naming a hub of another. Every URL here is invented.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from agent_runner import hub_binding
from agent_runner.central.builds import Refused
from agent_runner.central.external import SOURCE_NOT_ALLOWED, Git
from agent_runner.github import client, ops

DEV = "https://dev-agent.example.test"
STG = "https://stg-agent.example.test"
PRD = "https://agent.example.test"


@pytest.mark.parametrize("hub", [DEV, STG, PRD, "http://127.0.0.1:8788"])
def test_a_device_configured_for_the_hub_it_is_enrolled_to_is_not_refused(hub: str) -> None:
    """The same code in every environment: nothing is refused while the two hubs agree, whatever the host."""
    assert hub_binding.bind(hub, hub) is True
    hub_binding.check()
    asyncio.run(client._bound(httpx.Request("GET", "https://api.github.com/repos/synthetic-org/alpha")))


@pytest.mark.parametrize(("enrolled", "configured"), [(DEV, PRD), (STG, PRD), (PRD, DEV), (DEV, STG)])
def test_a_device_configured_for_another_hub_sends_nothing_to_github(
    enrolled: str, configured: str, tmp_path: Path
) -> None:
    """A production-looking hub URL on a device enrolled to a DEV hub (and every other mix) fails closed: every GitHub
    request is refused before it is sent - an API call, a Git fetch, an external rule's source - with `rights_denied`
    for an operation and no URL in the text."""
    assert hub_binding.bind(enrolled, configured) is False
    with pytest.raises(hub_binding.HubMismatch) as mismatch:
        hub_binding.check()
    assert "example.test" not in str(mismatch.value)
    for url in ("https://api.github.com/repos/synthetic-org/alpha", "https://github-double.test/graphql"):
        with pytest.raises(client.HubMismatchRefused) as refused:
            asyncio.run(client._bound(httpx.Request("POST", url)))
        assert client.refused_here(refused.value)
        failed = ops.failure(refused.value)
        assert (failed.code, "example.test" in str(failed)) == ("rights_denied", False)
    ran: list[list[str]] = []

    def run(argv: Sequence[str], cwd: Path | None) -> str:
        ran.append(list(argv))
        return ""

    git = Git(run=run)
    source = "https://github-double.test/synthetic-org/alpha.git"
    with pytest.raises(Refused) as resolved:
        git.resolve(source, "v1")
    with pytest.raises(Refused) as fetched:
        git.fetch(source, "a" * 40, tmp_path / "src")
    assert (resolved.value.code, fetched.value.code, ran) == (SOURCE_NOT_ALLOWED, SOURCE_NOT_ALLOWED, [])


def test_a_process_that_loaded_no_identity_is_not_judged() -> None:
    hub_binding.unbind()
    hub_binding.check()
