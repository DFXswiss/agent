"""`POST /runners/workvm` (`{"enable": bool, "pool_size": p, "browser_idle_seconds": s}`): work VMs on every runner
for the work VM scenario (docs/platform/spec/13-work-vm.md, ADR-059). Self mode in TEST_MODE
(`AGENT_RUNNER_WORKVM_SLOTS_SELF`: the runner's own account and Lima home, no host filter). No fixed number of work
VMs exists (ADR-075 addendum 2): the device admission decides by free RAM, CPU and disk. For each runner the run's work
image cache (`Context.workvm_image`, ensured before the run) is cloned once to `<runner prefix>wimg-e2e` (a run
instance: deleted with the run's other VMs) and registered `ready` in the runner's store; the settings are
environment variables the runner reads at start, so a runner whose settings change is restarted (same home: identity
and store stay). `{"enable": false}` takes the settings away again. `browser_idle_seconds` (60-3600) sets the idle
teardown of platform browser sessions (KOR-44). Answers `{runner: {"image": name | null, "restarted": bool}}`."""

from __future__ import annotations

import re
from typing import Any

from orchestrator.context import Context
from orchestrator.control import Route, RouteError
from orchestrator.services import Runner

BASE_SUFFIX = "wimg-e2e"
VARIABLES = {
    "pool_size": "AGENT_RUNNER_WORKVM_POOL_SIZE",
    "browser_idle_seconds": "AGENT_RUNNER_BROWSER_IDLE_SECONDS",
}
SELF = "AGENT_RUNNER_WORKVM_SLOTS_SELF"
LIMITS = {"pool_size": (0, 4), "browser_idle_seconds": (60, 3600)}
STEP_TIMEOUT_S = 300.0
REGISTER = """import sys
from datetime import UTC, datetime
from pathlib import Path
import psycopg
pg = Path(sys.argv[1]).expanduser() / "pg"
port = (pg / "port").read_text(encoding="utf-8").strip()
with psycopg.connect(
    host="127.0.0.1", port=port, user="agent", dbname="agent_runner", passfile=str(pg / "pgpass"), autocommit=True
) as conn:
    conn.execute(
        "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
        " ON CONFLICT (name) DO UPDATE SET state = 'ready'",
        (sys.argv[2], datetime.now(UTC)),
    )
"""
USAGE = 'body must be {"enable": true|false, "pool_size"?: n, "browser_idle_seconds"?: n}'


def _settings(body: Any) -> tuple[bool, dict[str, int]]:
    if (
        not isinstance(body, dict)
        or not set(body) <= {"enable", *VARIABLES}
        or not isinstance(body.get("enable"), bool)
    ):
        raise RouteError(400, "invalid", USAGE)
    out = {}
    for key, value in body.items():
        if key == "enable":
            continue
        low, high = LIMITS[key]
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise RouteError(400, "invalid", f"{key} must be {low}..{high}")
        out[key] = value
    return body["enable"], out


def _prepare(ctx: Context, runner: Runner) -> str:
    """Clone the cache once to the runner's own base and register it; returns the base name."""
    base = runner.env["AGENT_RUNNER_VM_PREFIX"] + BASE_SUFFIX
    listing = runner.node.run(["limactl", "list", "--quiet"], env=runner.env, timeout=STEP_TIMEOUT_S)
    if base not in str(listing["stdout"]).split():
        done = runner.node.run(
            ["limactl", "clone", "--tty=false", ctx.workvm_image, base], env=runner.env, timeout=STEP_TIMEOUT_S
        )
        if done["rc"] != 0:
            raise RouteError(500, "failed", f"{runner.name}: clone failed: {done['stderr'].strip()[-300:]}")
    home = runner.env["AGENT_RUNNER_HOME"]
    done = runner.node.run([ctx.agent_python, "-c", REGISTER, home, base], env=runner.env, timeout=STEP_TIMEOUT_S)
    if done["rc"] != 0:
        raise RouteError(500, "failed", f"{runner.name}: register failed: {done['stderr'].strip()[-300:]}")
    return base


def post_workvm(ctx: Context, _params: dict[str, str], body: Any) -> tuple[int, Any]:
    enable, settings = _settings(body)
    if enable and not ctx.workvm_image:
        raise RouteError(409, "no_work_image", "no work image in this run (a spec with @needs-workvm ensures it)")
    out: dict[str, Any] = {}
    for name, runner in sorted(ctx.runners.items()):
        before = {variable: runner.env.get(variable) for variable in (*VARIABLES.values(), SELF)}
        for key, variable in VARIABLES.items():
            runner.env.pop(variable, None)
            if enable and key in settings:
                runner.env[variable] = str(settings[key])
        runner.env.pop(SELF, None)
        if enable:
            runner.env[SELF] = "1"
        image = _prepare(ctx, runner) if enable else None
        after = {variable: runner.env.get(variable) for variable in before}
        restart = after != before and runner.state() != "stopped"
        if restart:
            runner.stop()
            runner.start()
        out[name] = {"image": image, "restarted": restart}
    return 200, out


def post_kill(ctx: Context, _params: dict[str, str], body: Any) -> tuple[int, Any]:
    """`POST /runners/workvm/kill` (`{"lima_name": "<runner prefix>wvm-<8 hex>"}`): stops a work VM of a runner by force
    (`limactl stop -f`), as if it failed: the runner's row stays `running` (E2E-66, a browser VM that fails)."""
    name = body.get("lima_name") if isinstance(body, dict) and set(body) == {"lima_name"} else None
    for runner in ctx.runners.values():
        prefix = runner.env.get("AGENT_RUNNER_VM_PREFIX", "")
        if isinstance(name, str) and prefix and re.fullmatch(re.escape(prefix) + r"wvm-[0-9a-f]{8}", name):
            done = runner.node.run(["limactl", "stop", "-f", name], env=runner.env, timeout=STEP_TIMEOUT_S)
            return 200, {"runner": runner.name, "rc": done["rc"]}
    raise RouteError(400, "invalid", 'body must be {"lima_name": "<runner prefix>wvm-<8 hex>"} of a runner of the run')


ROUTES = [Route("POST", "/runners/workvm", post_workvm), Route("POST", "/runners/workvm/kill", post_kill)]
