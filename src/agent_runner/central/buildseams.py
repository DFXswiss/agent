"""The inputs of the executor's image builds that other pull requests build (ADR-538 section 4c points 1 and 9).

Each is read here and nowhere else, so the steps are complete and tested while they are missing, and wiring one is a
change of this module only:

- `verify` - the check of a rule's item against the platform root (04-crypto.md section 4.15i,
  `agent_runner.crypto.centralsecrets.buildrule.verify` of pull request #1397). Until a later pull request wires this
  module to it every item is refused, so no rule is carried out.
- `refusal`, `conflict` - the content check of a rule and the check across the rules of the format (#1397).
- `record` - the newest opened body of a central record of the kinds `registry_token` and `github_app` sealed to this
  executor (`agent_runner.relay.secrets.CentralSecrets`, kinds of #1397); until the wiring pull request none is read.
- `channel_ready` - the archive channel of this executor carries archives (ADR-538 section 4b point 3): it comes with
  the archive channel's transport (D-538-6), task #1589 on agent.dfx.swiss; until then the executor announces no
  `central.builds` (`agent_runner.central.buildrun.configured`).
- `fetch_head`, `upload_image` - the runner device's side of the archive channel (`agent_runner.ci.central_build`):
  the head archive down and the image archive up; they come with the archive channel's transport (D-538-6), task
  #1589 on agent.dfx.swiss, until then the device announces no `ci.central_build`.
- `run_build` - the CI area's build without a repository (`agent_runner.ci.central_build.build`), built.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any


class Missing(Exception):
    """An input that is not built yet."""


def verify(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """The verified rule (module docstring); refused until the wiring pull request."""
    del item
    raise Missing("build_rules")


def refusal(rule: Mapping[str, Any]) -> str | None:
    """The content check of a rule (`buildrule.rule_refusal` of #1397, with the sizes of the package catalogue);
    until the wiring pull request no rule verifies, so none reaches it."""
    del rule
    return None


def conflict(rule: Mapping[str, Any], others: list[Mapping[str, Any]]) -> str | None:
    """The check across the rules in force (`buildrule.conflict` of #1397); until the wiring pull request none reaches
    it."""
    del rule, others
    return None


def record(context: Any, kind: str, name: str) -> Mapping[str, Any]:
    """The opened body of a record (module docstring); none until the wiring pull request."""
    del context, kind, name
    raise Missing("records")


def channel_ready(context: Any) -> bool:
    """The archive channel carries archives (module docstring); never before the archive channel's transport
    (D-538-6), task #1589 on agent.dfx.swiss."""
    del context
    return False


async def fetch_head(context: Any, order: Mapping[str, Any], target: Path) -> None:
    """The head archive of a build from the executor the hub named, over its archive channel (kind `ci_head`, sealed
    to this device's key, each part signed by the executor), into `target` (module docstring); it comes with
    the archive channel's transport (D-538-6), task #1589 on agent.dfx.swiss."""
    del context, order, target
    raise Missing("archive_channel")


async def upload_image(context: Any, order: Mapping[str, Any], path: Path) -> None:
    """The image archive of a build to the executor over its archive channel (kind `ci_image`, sealed to the
    executor's key, each request signed by this device); it comes with
    the archive channel's transport (D-538-6), task #1589 on agent.dfx.swiss."""
    del context, order, path
    raise Missing("archive_channel")


async def run_build(context: Any, order: Mapping[str, Any], head: Path) -> Any:
    """The CI area's build without a repository (`agent_runner.ci.central_build.build`, `Area.build_head`): the
    platform's fixed command in a fresh CI VM of scope `ci` with the order's cores and limits, from the head archive
    `head` in the device's spool; `agent_runner.ci.central_build.Built`."""
    from agent_runner.ci import central_build  # noqa: PLC0415 - the device's build job imports these seams

    return await central_build.build(context, order, head)
