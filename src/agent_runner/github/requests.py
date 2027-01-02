"""Device-request handlers of the GitHub area (`<area>/requests.py:HANDLERS`, ADR-027 section 4): `github.connect`
(`github.device_flow`), `github.release_review` (`release_review`, ADR-1821 section 7), `github.person_act`
(`person_act`, ADR-3726) and `github.request` (`general_request`, ADR-5867), of which only the central executor carries
out the last three and every other device refuses them. No device reads the state of a pull request: the hub keeps it
(ADR-1137, ADR-1316)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import general_request, person_act
from agent_runner.github.device_flow import connect
from agent_runner.github.release_review import KIND, give

HANDLERS: dict[str, Callable[..., Any]] = {
    "github.connect": connect,
    KIND: give,
    person_act.KIND: person_act.act,
    general_request.KIND: general_request.request,
}
