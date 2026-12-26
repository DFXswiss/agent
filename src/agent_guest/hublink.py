"""The session VM's own link to the hub (ML-06 second part, ADR-2020 D-2020-7 and D-2020-9, contracts/changes/ML-06.md;
guest change ``GUEST-HUB-LINK``).

The runner hands the control process the single-use code of the VM's link once (``POST /v1/hub-link``,
``control_routes/hub_link.py``). The control process then speaks to the hub itself, over the VM's HTTPS egress:

1. **Sign-in.** It creates an Ed25519 key of its own (``bootkey.ed25519_key``, the pinned library of the boot key) and
   signs in with the code (``POST /v1/guest/enroll``, a proof over ``agent-guest-enroll/v1``, the code and the key),
   within ``ENROLL_DEADLINE_S`` and before the code ends; a ``429`` is sent again after its ``Retry-After`` within that
   deadline. The sign-in runs in a thread of its own beside the route's answer, so the runner never waits for the hub;
   it learns the outcome from the hub (``enrolled``). A new link replaces the kept one only once its sign-in succeeded.
2. **Reports.** Every ``report_s`` seconds (the hub's figure, ``REPORT_S`` until it names one) it reports the VM's
   health signed with the key (``POST /v1/guest/health``): ``helper_ok`` while the VM is not broken and assigned (a
   session VM has no job helper; its control process answers for it with the runner's own check), ``jobs_running``
   0, its uptime, numbered by ``seq``. A report the hub answers ``401 key_revoked`` drops the link while it is still
   the one reported for, so the VM keeps no ended link; the runner then hands a new code.

The key and the code never leave this process: no file, journal record, log line or socket holds them, and a restart of
the process or of the VM draws a new key, whose link the runner asks for again (the hub names the old one silent). No
content of the VM goes to the hub, only the figures of the report (rule E-67). Every call has a time limit
(``CALL_TIMEOUT_S``) and goes to the hub's origin the runner named without a proxy of the environment.
"""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_guest import bootkey

ENROLL_CONTEXT = "agent-guest-enroll/v1"
HEALTH_CONTEXT = "agent-guest-health/v1"
"""The contexts of the two signed texts (`agent_hub.guestlink.store.enroll_text` and `health_text`)."""
ENROLL_DEADLINE_S = 8.0
"""The one deadline of a sign-in, its retries after `429` included (the work image's `ENROLL_DEADLINE_S`)."""
CALL_TIMEOUT_S = 5.0
"""The time limit of one call to the hub."""
REPORT_S = 30
"""How often the guest reports until the hub names its figure (`agent_hub.guestlink.store.REPORT_S`)."""
REPORT_S_MAX = 3600
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
UPTIME_FILE = "/proc/uptime"

Post = Callable[[str, dict[str, Any]], "Answer"]


@dataclass(frozen=True)
class Answer:
    """The hub's answer to one call: its status, its JSON object (None when it sent none) and its `Retry-After`."""

    status: int
    body: dict[str, Any] | None
    retry_after: float | None = None

    @property
    def error(self) -> str | None:
        return None if self.body is None or not isinstance(self.body.get("error"), str) else self.body["error"]


def _retry_after(value: str | None) -> float | None:
    try:
        return None if value is None else max(0.0, float(value))
    except ValueError:
        return None


def _parsed(raw: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def http_post(url: str, body: dict[str, Any]) -> Answer:
    """One JSON `POST` to the hub within `CALL_TIMEOUT_S`, without a proxy of the environment; a failure of the network
    is status 0."""
    data = json.dumps(body, separators=(",", ":")).encode("ascii")
    request = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=CALL_TIMEOUT_S) as response:
            return Answer(response.status, _parsed(response.read()))
    except urllib.error.HTTPError as error:
        retry = _retry_after(error.headers.get("Retry-After") if error.headers is not None else None)
        return Answer(error.code, _parsed(error.read()), retry)
    except (OSError, ValueError):  # URLError, a timeout, a refused or reset connection
        return Answer(0, None)


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def parse_time(text: str) -> float:
    """The epoch seconds of a time of the contract's form (`common.json#/$defs/time`), `ValueError` otherwise."""
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=UTC).timestamp()


def format_time(epoch: float) -> str:
    moment = datetime.fromtimestamp(epoch, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def uptime_s() -> int:
    """The VM's uptime in whole seconds (0 when the kernel's file cannot be read)."""
    try:
        return int(float(Path(UPTIME_FILE).read_text(encoding="ascii").split()[0]))
    except (OSError, ValueError, IndexError):
        return 0


def _log(line: str) -> None:
    sys.stderr.write(f"agent-guest-control: hub_link {line}\n")


@dataclass
class _Link:
    hub: str
    link: str
    key: Any
    seq: int = 0


class HubLink:
    """The link of this VM's control process: at most one kept link, a sign-in thread per code and one report thread."""

    def __init__(
        self,
        healthy: Callable[[], bool],
        *,
        post: Post = http_post,
        new_key: Callable[[], Any] = bootkey.ed25519_key,
        wall: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        uptime: Callable[[], int] = uptime_s,
    ) -> None:
        self.healthy = healthy
        self.post = post
        self.new_key = new_key
        self.wall = wall
        self.monotonic = monotonic
        self.uptime = uptime
        self.report_s = REPORT_S
        self._lock = threading.Lock()
        self._kept: _Link | None = None
        self._stopped = threading.Event()
        self._reporter: threading.Thread | None = None

    @property
    def link(self) -> str | None:
        """The ID of the kept link, None without one."""
        with self._lock:
            return None if self._kept is None else self._kept.link

    def take(self, code: str, hub: str, expires_at: float) -> threading.Thread:
        """Sign in with `code` at `hub` in a thread of its own (module docstring, point 1) and start the reports once;
        `ValueError` for a code that ended already."""
        remaining = expires_at - self.wall()
        if remaining <= 0:
            raise ValueError("code_expired")
        deadline = self.monotonic() + min(ENROLL_DEADLINE_S, remaining)
        thread = threading.Thread(target=self.enroll, args=(code, hub, deadline), name="agent-guest-hublink-enroll")
        thread.daemon = True
        thread.start()
        with self._lock:
            if self._reporter is None and not self._stopped.is_set():
                self._reporter = threading.Thread(target=self._report_loop, name="agent-guest-hublink-report")
                self._reporter.daemon = True
                self._reporter.start()
        return thread

    def enroll(self, code: str, hub: str, deadline: float) -> bool:
        """One sign-in, sent again after a `429` within `deadline` (monotonic seconds); True once the hub took it."""
        key = self.new_key()
        public = b64u(key.public_key().public_bytes_raw())
        proof = b64u(key.sign(f"{ENROLL_CONTEXT}\n{code}\n{public}".encode("ascii")))
        body = {"schema": "guest-enroll/v1", "code": code, "public_key": public, "proof": proof}
        while not self._stopped.is_set():
            answer = self.post(f"{hub}/v1/guest/enroll", body)
            link = None if answer.body is None else answer.body.get("link")
            if answer.status == 200 and isinstance(link, str):
                with self._lock:
                    self._kept = _Link(hub=hub, link=link, key=key)
                self._take_period(answer.body)
                _log(f"enrolled link={link}")
                return True
            wait = answer.retry_after
            if answer.status != 429 or wait is None or self.monotonic() + wait >= deadline:
                _log(f"enroll_failed status={answer.status} error={answer.error or '-'}")
                return False
            self._stopped.wait(wait)
        return False

    def _take_period(self, body: dict[str, Any] | None) -> None:
        """The hub's `report_s` when it names a valid one; else the figure held stays (logged)."""
        value = None if body is None else body.get("report_s")
        if type(value) is int and 1 <= value <= REPORT_S_MAX:
            self.report_s = value
            return
        _log("report_s_unreadable cause=decision_missing")

    def report(self) -> int | None:
        """One signed report of the kept link (module docstring, point 2); the hub's status, None without a link."""
        with self._lock:
            kept = self._kept
            if kept is None:
                return None
            kept.seq += 1
            seq = kept.seq
        helper = self.healthy()
        sent_at, uptime = format_time(self.wall()), self.uptime()
        lines = (HEALTH_CONTEXT, kept.link, str(seq), sent_at, str(uptime), "true" if helper else "false", "0")
        body = {
            "schema": "guest-health/v1",
            "link": kept.link,
            "seq": seq,
            "sent_at": sent_at,
            "uptime_s": uptime,
            "helper_ok": helper,
            "jobs_running": 0,
            "sig": b64u(kept.key.sign("\n".join(lines).encode("ascii"))),
        }
        answer = self.post(f"{kept.hub}/v1/guest/health", body)
        if answer.status == 200:
            self._take_period(answer.body)
        elif answer.status == 401 and answer.error == "key_revoked":
            with self._lock:
                if self._kept is kept:
                    self._kept = None
            _log(f"revoked link={kept.link}")
        return answer.status

    def _report_loop(self) -> None:
        while not self._stopped.wait(self.report_s):
            try:
                self.report()
            except Exception as error:  # one failed report never ends the reports; the next period tries again
                _log(f"report_failed error={type(error).__name__}")

    def stop(self) -> None:
        """End the reports and every sign-in that waits; the key goes with the process."""
        self._stopped.set()
