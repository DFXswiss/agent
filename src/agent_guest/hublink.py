"""The session VM's own link to the hub (ML-06 second part, ADR-2020 D-2020-7 and D-2020-9, contracts/changes/ML-06.md;
guest change ``GUEST-HUB-LINK``).

The runner hands the control process the single-use code of the VM's link once (``POST /v1/hub-link``,
``control_routes/hub_link.py``). The control process then speaks to the hub itself, over the VM's HTTPS egress:

1. **Sign-in.** It creates an Ed25519 key of its own (``bootkey.ed25519_key``, the pinned library of the boot key) and
   signs in with the code (``POST /v1/guest/enroll``, a proof over ``agent-guest-enroll/v1``, the code and the key),
   within ``ENROLL_DEADLINE_S`` and before the code ends: every call is bounded by the time left, and a ``429`` is sent
   again after its ``Retry-After`` (whole seconds) within that deadline. Only an answer inside its contract
   (``guest-enroll.response.json``: the link and ``report_s`` 30) that arrives before the deadline installs the link;
   any other answer, and a ``429`` without a readable ``Retry-After``, installs nothing and is no instruction
   (``decision_missing``); the runner hands a new code. The sign-in runs in a thread of its own beside the route's
   answer, so the runner never waits for the hub; it learns the outcome from the hub (``enrolled``). A new link
   replaces the kept one only once its sign-in succeeded.
2. **Reports.** From the first installed link on, every ``report_s`` seconds (the hub's figure) it reports the VM's
   health signed with the key (``POST /v1/guest/health``): ``helper_ok`` while the VM is not broken and assigned (a
   session VM has no job helper; its control process answers for it with the runner's own check), ``jobs_running``
   0, its uptime, numbered by ``seq``. A report whose answer is the hub's own error body ``{"error": <code>}`` naming
   the link no more - ``401 key_revoked`` (it ended), ``401 key_unknown`` (the hub does not know it) or ``404
   not_found`` (the switch is off, its routes are gone) - drops the link while it is still the one reported for: the VM
   keeps no withdrawn link and reports no more until a new code signs in, which the runner hands while the hub asks for
   links. Any other answer, also a ``404`` or ``401`` without exactly that body (an intermediary's page), keeps the
   link, and the next period reports again.

The key and the code never leave this process: no file, journal record, log line or socket holds them, and a restart of
the process or of the VM draws a new key, whose link the runner asks for again (the hub names the old one silent). No
content of the VM goes to the hub, only the figures of the report (rule E-67). Every call has a time limit
(``CALL_TIMEOUT_S``) and goes to the hub's origin the runner named without a proxy of the environment.
"""

from __future__ import annotations

import base64
import json
import re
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
"""The one deadline of a sign-in, every call and its retries after `429` included (the work image's
`ENROLL_DEADLINE_S`)."""
CALL_TIMEOUT_S = 5.0
"""The time limit of one call to the hub."""
REPORT_FORM = 30
"""The one `report_s` the contracts allow in the hub's answers (`guest-enroll.response.json`,
`guest-health.response.json`: `const`); an answer naming another installs nothing and changes nothing."""
ENROLL_FIELDS = frozenset({"link", "report_s"})
LINK_WITHDRAWN: dict[int, frozenset[str]] = {
    401: frozenset({"key_revoked", "key_unknown"}),
    404: frozenset({"not_found"}),
}
"""The answers to a report by which the hub names the link no more, per status: `401 key_revoked` (it ended) and
`401 key_unknown` (the hub does not know it, `agent_hub.guestlink.store.health`), and `404 not_found`, the hub's answer
to a path it has no route for, which a route of the switch `guest_hub_link` is while the switch is off
(`agent_hub.http.routing.served_routes`, `agent_hub.http.handlers.http_error`). Each counts only as the hub's own error
body (`agent_hub.errors.error_body`, `common.json#/$defs/error`): exactly `{"error": <code>}` (`withdrawn`)."""
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.ASCII)
"""`common.json#/$defs/uuid`, the form of the enrollment's `link`."""
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
UPTIME_FILE = "/proc/uptime"

Post = Callable[[str, dict[str, Any], float], "Answer"]
"""One call to the hub: its URL, its body and its time limit in seconds."""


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
    """The delay in seconds of a `Retry-After` of whole seconds (RFC 9110 `delay-seconds`); None for anything else - a
    negative, fractional or unreadable value is no instruction of the hub."""
    text = None if value is None else value.strip()
    return float(text) if text and text.isascii() and text.isdigit() else None


def enrolled_answer(body: dict[str, Any] | None) -> tuple[str, int] | None:
    """The link and period of an enrollment answer exactly as `guest-enroll.response.json` allows it, else None."""
    if body is None or set(body) != ENROLL_FIELDS:
        return None
    link, report_s = body["link"], body["report_s"]
    if not isinstance(link, str) or UUID_RE.fullmatch(link) is None or type(report_s) is not int:
        return None
    return (link, report_s) if report_s == REPORT_FORM else None


def withdrawn(answer: Answer) -> bool:
    """Whether a report's answer is the hub's own error body by which it names the link no more (`LINK_WITHDRAWN`):
    exactly `{"error": <code>}` with a code of its status; anything else - no JSON, another code, another shape - is
    no such answer."""
    body = answer.body
    return body is not None and set(body) == {"error"} and body["error"] in LINK_WITHDRAWN.get(answer.status, ())


def _parsed(raw: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def http_post(url: str, body: dict[str, Any], timeout: float = CALL_TIMEOUT_S) -> Answer:
    """One JSON `POST` to the hub within `timeout` seconds, without a proxy of the environment; a failure of the network
    is status 0."""
    data = json.dumps(body, separators=(",", ":")).encode("ascii")
    request = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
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
        self.report_s: int | None = None
        """The hub's period, named by the enrollment answer that installed the kept link; None before."""
        self._lock = threading.Lock()
        self._kept: _Link | None = None
        self._stopped = threading.Event()
        self._reporter: threading.Thread | None = None
        self._reports = False
        """Whether a link installed starts the reports: set by `take`, the route's way in (a bare `enroll` reports
        only when asked)."""

    @property
    def link(self) -> str | None:
        """The ID of the kept link, None without one."""
        with self._lock:
            return None if self._kept is None else self._kept.link

    def take(self, code: str, hub: str, expires_at: float) -> threading.Thread:
        """Sign in with `code` at `hub` in a thread of its own (module docstring, point 1); the reports start with the
        first link installed. `ValueError` for a code that ended already."""
        remaining = expires_at - self.wall()
        if remaining <= 0:
            raise ValueError("code_expired")
        deadline = self.monotonic() + min(ENROLL_DEADLINE_S, remaining)
        self._reports = True
        thread = threading.Thread(target=self.enroll, args=(code, hub, deadline), name="agent-guest-hublink-enroll")
        thread.daemon = True
        thread.start()
        return thread

    def enroll(self, code: str, hub: str, deadline: float) -> bool:
        """One sign-in within `deadline` (monotonic seconds): every call is bounded by the time left, a `429` is sent
        again after its `Retry-After` while it fits, and only an answer inside the contract that arrives before the
        deadline installs the link; True once it did."""
        key = self.new_key()
        public = b64u(key.public_key().public_bytes_raw())
        proof = b64u(key.sign(f"{ENROLL_CONTEXT}\n{code}\n{public}".encode("ascii")))
        body = {"schema": "guest-enroll/v1", "code": code, "public_key": public, "proof": proof}
        while not self._stopped.is_set():
            left = deadline - self.monotonic()
            if left <= 0:
                _log("enroll_failed status=0 error=deadline")
                return False
            answer = self.post(f"{hub}/v1/guest/enroll", body, min(CALL_TIMEOUT_S, left))
            if self.monotonic() >= deadline:
                _log(f"enroll_failed status={answer.status} error=deadline")  # a late answer installs nothing
                return False
            if answer.status == 200:
                return self._install(hub, key, enrolled_answer(answer.body))
            wait = answer.retry_after
            if answer.status == 429 and wait is None:
                _log("enroll_failed status=429 error=retry_after_unreadable cause=decision_missing")
                return False
            if answer.status != 429 or wait is None or self.monotonic() + wait >= deadline:
                _log(f"enroll_failed status={answer.status} error={answer.error or '-'}")
                return False
            self._stopped.wait(wait)
        return False

    def _install(self, hub: str, key: Any, taken: tuple[str, int] | None) -> bool:
        """Keep the link of an enrollment answer inside its contract and start the reports once; an answer outside it
        installs nothing (`decision_missing`)."""
        if taken is None:
            _log("enroll_failed status=200 error=answer_invalid cause=decision_missing")
            return False
        link, report_s = taken
        with self._lock:
            self._kept = _Link(hub=hub, link=link, key=key)
            self.report_s = report_s
            if self._reports and self._reporter is None and not self._stopped.is_set():
                self._reporter = threading.Thread(target=self._report_loop, name="agent-guest-hublink-report")
                self._reporter.daemon = True
                self._reporter.start()
        _log(f"enrolled link={link}")
        return True

    def _take_period(self, body: dict[str, Any] | None) -> None:
        """A report's answer names the contract's `report_s` again; any other answer changes nothing (logged)."""
        value = None if body is None or set(body) != {"report_s"} else body["report_s"]
        if type(value) is int and value == REPORT_FORM:
            self.report_s = REPORT_FORM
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
        answer = self.post(f"{kept.hub}/v1/guest/health", body, CALL_TIMEOUT_S)
        if answer.status == 200:
            self._take_period(answer.body)
        elif withdrawn(answer):
            with self._lock:
                if self._kept is kept:
                    self._kept = None
            _log(f"revoked link={kept.link} status={answer.status} error={answer.error or '-'}")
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
