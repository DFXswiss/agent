"""``POST /v1/profile`` of the control socket (03-api.md section 7.1, 05-runner.md section 5.6, ADR-465).

The runner asks for it when a platform operator requested a profile (device request ``process.profile``). Only the
control socket serves it - root:``agent-ctl`` 0660 behind the bearer control token, reached by the runner host through
Lima's socket forward -, never ``api.sock`` or the API port, so no session can start a capture.

Body (``guest/profile.request.json``): ``process`` (``control``: this process; ``server``: the API process, the main
PID of ``agent-guest-api.service``) and the options of ``profiler.parse_options``. The capture runs as root with the
pinned py-spy (``profiler.PY_SPY``), ``--nonblocking`` except with ``native`` (``profiler.argv``) and never with local
variables. Answers:

* ``200`` ``{process, mode, pid, format, bytes, sha256, data}`` (``profiler.pack``: gzip in base64);
* ``409 state_conflict``: a capture of this process runs (one at a time per process);
* ``503 unavailable``: no API process, no py-spy, py-spy failed or timed out, or the output exceeds the bound.

Every capture is written to the unit's journal (stderr): ``agent-guest-control: profile process=… mode=… seconds=…
rate=… flags=… result=ok|<code> bytes=…``; the runner journals who asked for it.
"""

from __future__ import annotations

import os
import subprocess
import sys

from agent_guest import profiler
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Request, Response, Route, json_response

API_UNIT = "agent-guest-api.service"
SYSTEMCTL = "/usr/bin/systemctl"
PROCESSES = ("control", "server")
ERRORS = {"busy": "state_conflict", "request_invalid": "request_invalid", "locals": "request_invalid"}


def api_pid(run: profiler.Run = subprocess.run) -> int | None:
    """The main PID of the API unit (None when it does not run or systemd cannot be asked)."""
    try:
        done = run(
            [SYSTEMCTL, "show", "--property=MainPID", "--value", API_UNIT],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = bytes(done.stdout or b"").decode("ascii", "replace").strip()
    return int(text) if done.returncode == 0 and text.isdigit() and int(text) > 0 else None


def pid_of(process: str) -> int | None:
    return os.getpid() if process == "control" else api_pid()


def _journal(fields: dict[str, object]) -> None:
    sys.stderr.write(f"agent-guest-control: profile {profiler.fields_text(fields)}\n")
    sys.stderr.flush()


def capture(context: ControlContext, request: Request) -> Response:
    body = dict(request.data)
    process = str(body.pop("process"))
    fields: dict[str, object] = {"process": process}
    try:
        options = profiler.parse_options(body)
        fields["mode"] = options.mode
        if options.mode == "record":
            fields.update(seconds=options.seconds, rate=options.rate)
        fields["flags"] = ",".join(options.flags) or "-"
        profiler.CAPTURES.acquire(process)
        try:
            pid = pid_of(process)
            if pid is None:
                raise profiler.ProfileError("not_running")
            data = profiler.capture(pid, options)
        finally:
            profiler.CAPTURES.release(process)
        packed = profiler.pack(data, options)  # too_large here, before anything is sent
    except profiler.ProfileError as error:
        _journal({**fields, "result": error.code})
        raise HttpError(ERRORS.get(error.code, "unavailable")) from None
    _journal({**fields, "result": "ok", "bytes": len(data)})
    return json_response({"process": process, "mode": options.mode, "pid": pid, **packed})


ROUTES = [Route("POST", "/v1/profile", capture, request_schema="guest/profile.request.json")]
