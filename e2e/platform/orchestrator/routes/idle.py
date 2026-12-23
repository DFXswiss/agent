"""`POST /runners/idle` (`{"seconds": n}` or `{"seconds": null}`): the idle interval of every runner (the hub's
`decisions.idle.session_s`, ADR-820; 05-runner.md section 6.3: an `idle` main session is suspended after it), for the
resume scenario (E2E-13). The run sets it as the device override of each runner at the hub (`orchestrator.decisions`);
a running runner whose value changes is restarted with the hub's new value (same home: identity, store and VMs stay);
`null` withdraws the override, so the platform default applies again. The hub refuses values below the minimum
(60 s). Answers `{runner: {"seconds": n | null, "restarted": bool}}`."""

from __future__ import annotations

from typing import Any

from orchestrator import decisions
from orchestrator.context import Context
from orchestrator.control import Route, RouteError

FIELD = "idle.session_s"
MINIMUM_S = 60
MAXIMUM_S = 604_800


def post_idle(ctx: Context, _params: dict[str, str], body: Any) -> tuple[int, Any]:
    seconds = body.get("seconds", 0) if isinstance(body, dict) else 0
    valid = seconds is None or (
        isinstance(seconds, int) and not isinstance(seconds, bool) and MINIMUM_S <= seconds <= MAXIMUM_S
    )
    if not valid:
        raise RouteError(400, "invalid", f'body must be {{"seconds": {MINIMUM_S}..{MAXIMUM_S} | null}}')
    out = {}
    for name, runner in sorted(ctx.runners.items()):
        changed = decisions.override(ctx, runner, {FIELD: seconds})
        restart = changed and runner.state() != "stopped"
        if restart:
            decisions.restart(runner)
        out[name] = {"seconds": seconds, "restarted": restart}
    return 200, out


ROUTES = [Route("POST", "/runners/idle", post_idle)]
