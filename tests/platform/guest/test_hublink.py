"""U-GUEST-hublink (ML-06 second part, contracts/changes/ML-06.md, guest change `GUEST-HUB-LINK`): the session VM's
control process signs in at the hub with a key of its own and reports the VM's health there.

- The sign-in and every report are signed over exactly the texts the hub checks (`agent_hub.guestlink.store`), and
  their bodies are bodies the hub's models take.
- A sign-in is sent again after `429` only within its deadline; a failed sign-in keeps the link the guest holds.
- The hub's own error bodies `401 key_revoked`, `401 key_unknown` and `404 not_found` (the hub's switch off) drop the
  link only while it is the one reported for, and the reports for it end; any other `404` or `401` (no JSON, another
  code, another shape) keeps it; reports are numbered and carry whether the VM is healthy.
- A code that ended is refused; the HTTP call reads the status, the error and `Retry-After`, and a failure of the
  network is status 0.
- The control socket's `POST /v1/hub-link` answers `{}` at once, keeps one link per control process, refuses a code
  that ended and a body outside its contract with `400`, and the link stops with the control process.
"""

from __future__ import annotations

import base64
import http.server
import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agent_guest import hublink
from agent_guest.control import ControlContext
from agent_guest.control_routes import hub_link as hub_link_routes
from agent_guest.hublink import Answer, HubLink
from agent_hub.guestlink import store
from agent_hub.guestlink.models import EnrollRequest, HealthRequest
from tests.platform.guest.conftest import ControlClient

HUB = "https://hub.example"
LINK = "01930028-0000-7000-8000-0000000000e1"
NOW = 1_798_200_000.0


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Hub:
    """The hub's answers in turn, and every call the guest made."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.timeouts: list[float] = []

    def post(self, url: str, body: dict[str, Any], timeout: float) -> Answer:
        self.calls.append((url, body))
        self.timeouts.append(timeout)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _link(hub: Hub, *, healthy: bool = True) -> HubLink:
    return HubLink(
        lambda: healthy, post=hub.post, new_key=Ed25519PrivateKey.generate, wall=lambda: NOW, uptime=lambda: 42
    )


def _enrolled(hub: Hub, **kwargs: Any) -> HubLink:
    link = _link(hub, **kwargs)
    assert link.enroll(_code(), HUB, link.monotonic() + 5)
    return link


def _code() -> str:
    return hublink.b64u(bytes(range(32)))


OK = Answer(200, {"link": LINK, "report_s": 30})


def test_the_sign_in_is_signed_over_the_text_the_hub_checks() -> None:
    hub = Hub(OK)
    link = _enrolled(hub)
    [(url, body)] = hub.calls
    assert url == f"{HUB}/v1/guest/enroll"
    request = EnrollRequest.model_validate(body)
    key = Ed25519PublicKey.from_public_bytes(_decode(request.public_key))
    key.verify(_decode(request.proof), store.enroll_text(request.code, request.public_key))
    assert (link.link, link.report_s) == (LINK, 30)


def test_a_report_is_signed_numbered_and_names_the_vms_health() -> None:
    hub = Hub(OK)
    healthy = {"now": True}
    link = HubLink(
        lambda: healthy["now"], post=hub.post, new_key=Ed25519PrivateKey.generate, wall=lambda: NOW, uptime=lambda: 42
    )
    assert link.enroll(_code(), HUB, link.monotonic() + 5)
    public = _decode(hub.calls[0][1]["public_key"])
    assert link.report() == 200
    healthy["now"] = False
    assert link.report() == 200
    reports = [HealthRequest.model_validate(body) for url, body in hub.calls[1:] if url == f"{HUB}/v1/guest/health"]
    assert [(r.seq, r.helper_ok, r.jobs_running, r.uptime_s, r.link) for r in reports] == [
        (1, True, 0, 42, LINK),
        (2, False, 0, 42, LINK),
    ]
    for report in reports:
        Ed25519PublicKey.from_public_bytes(public).verify(_decode(report.sig), store.health_text(report))
    assert reports[0].sent_at == "2026-12-25T12:00:00.000Z"


def test_a_sign_in_is_sent_again_after_429_within_its_deadline_only() -> None:
    hub = Hub(Answer(429, {"error": "rate_limited"}, 0.01), OK)
    assert _link(hub).enroll(_code(), HUB, time.monotonic() + 5)
    assert len(hub.calls) == 2
    late = Hub(Answer(429, {"error": "rate_limited"}, 30.0))
    link = _link(late)
    assert not link.enroll(_code(), HUB, link.monotonic() + 1)
    assert (len(late.calls), link.link) == (1, None)


def test_a_failed_sign_in_keeps_the_link_the_guest_holds() -> None:
    hub = Hub(OK, Answer(404, {"error": "not_found"}))
    link = _enrolled(hub)
    assert not link.enroll(_code(), HUB, link.monotonic() + 5)
    assert link.link == LINK


def test_key_revoked_drops_the_link_and_ends_the_reports_for_it() -> None:
    hub = Hub(OK, Answer(401, {"error": "key_revoked"}))
    link = _enrolled(hub)
    assert link.report() == 401
    assert link.link is None
    assert link.report() is None  # no link: nothing is sent
    assert len(hub.calls) == 2


@pytest.mark.parametrize(
    "withdrawn",
    [Answer(401, {"error": "key_unknown"}), Answer(404, {"error": "not_found"})],
)
def test_a_withdrawn_link_is_forgotten_and_its_reports_end(withdrawn: Answer) -> None:
    """The hub's own error body names the link no more (it does not know it, or its switch is off and the route is
    gone, `agent_hub.http.handlers.http_error`): the guest drops it and sends nothing more for it (to-do 01a2b4f1,
    deactivation and rollback with existing guests)."""
    hub = Hub(OK, withdrawn)
    link = _enrolled(hub)
    assert link.report() == withdrawn.status
    assert (link.link, link.report()) == (None, None)
    assert len(hub.calls) == 2


@pytest.mark.parametrize(
    "answer",
    [
        Answer(404, None),  # an empty or HTML page of an intermediary, e.g. during a deploy
        Answer(404, {"error": "rate_limited"}),
        Answer(404, {"error": "key_unknown"}),
        Answer(404, {"error": "not_found", "detail": {}}),
        Answer(404, {"message": "not_found"}),
        Answer(401, None),
        Answer(401, {"error": "not_found"}),
        Answer(401, {"error": "key_revoked", "hint": "x"}),
    ],
)
def test_a_404_or_401_that_is_not_the_hubs_own_answer_keeps_the_link(answer: Answer) -> None:
    """Only exactly `{"error": <code>}` with a code of its status withdraws the link; every other answer keeps it, and
    the next period reports again (Review 2 of #3176)."""
    hub = Hub(OK, answer, Answer(200, {"report_s": 30}))
    link = _enrolled(hub)
    assert link.report() == answer.status
    assert link.link == LINK
    assert link.report() == 200


def test_another_refusal_keeps_the_link() -> None:
    hub = Hub(OK, Answer(429, {"error": "rate_limited"}, 1.0), Answer(0, None))
    link = _enrolled(hub)
    assert link.report() == 429
    assert link.report() == 0
    assert link.link == LINK


@pytest.mark.parametrize(
    "body",
    [
        {"link": LINK},  # no report_s
        {"link": LINK, "report_s": 0},
        {"link": LINK, "report_s": 60},  # inside the old 1..3600, outside the contract's 30
        {"link": LINK, "report_s": 30.0},
        {"link": LINK, "report_s": True},
        {"link": LINK, "report_s": "30"},
        {"link": "not-a-uuid", "report_s": 30},
        {"link": LINK.upper(), "report_s": 30},
        {"link": LINK, "report_s": 30, "extra": 1},
        {"report_s": 30},
        None,
    ],
)
def test_an_enrollment_answer_outside_the_contract_installs_nothing(
    body: dict[str, Any] | None, capsys: pytest.CaptureFixture[str]
) -> None:
    link = _link(Hub(Answer(200, body)))
    assert not link.enroll(_code(), HUB, link.monotonic() + 5)
    assert (link.link, link.report_s, link.report()) == (None, None, None)
    assert "error=answer_invalid cause=decision_missing" in capsys.readouterr().err


def test_a_report_answer_outside_the_contract_changes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    outside = (Answer(200, {"report_s": 60}), Answer(200, {"report_s": 30, "extra": 1}))
    link = _enrolled(Hub(OK, *outside, Answer(200, {"report_s": 30})))
    assert [link.report() for _ in range(3)] == [200, 200, 200]
    assert link.report_s == 30
    assert capsys.readouterr().err.count("report_s_unreadable cause=decision_missing") == 2


def test_the_reports_start_with_the_first_link_the_route_installs() -> None:
    refused, taken = _link(Hub(Answer(200, {"link": LINK}))), _link(Hub(OK))
    for made in (refused, taken):
        made.take(_code(), HUB, NOW + 600).join(5)
    assert (refused._reporter, taken._reporter is not None, taken.report_s) == (None, True, 30)
    taken.stop()


def test_a_429_without_a_readable_retry_after_is_no_instruction(capsys: pytest.CaptureFixture[str]) -> None:
    hub = Hub(Answer(429, {"error": "rate_limited"}, None), OK)
    link = _link(hub)
    assert not link.enroll(_code(), HUB, link.monotonic() + 5)
    assert (len(hub.calls), link.link) == (1, None)
    assert "status=429 error=retry_after_unreadable cause=decision_missing" in capsys.readouterr().err


def test_every_call_of_a_sign_in_is_bounded_by_the_time_left_and_a_late_answer_installs_nothing() -> None:
    clock = {"now": 100.0}
    hub = Hub(OK)

    def late(url: str, body: dict[str, Any], timeout: float) -> Answer:
        answer = hub.post(url, body, timeout)
        clock["now"] += timeout  # the answer comes at the end of the call's time limit
        return answer

    link = HubLink(
        lambda: True, post=late, new_key=Ed25519PrivateKey.generate, wall=lambda: NOW, monotonic=lambda: clock["now"]
    )
    assert not link.enroll(_code(), HUB, 102.0)
    assert (hub.timeouts, link.link) == ([2.0], None)
    in_time = Hub(OK)
    fresh = HubLink(lambda: True, post=in_time.post, new_key=Ed25519PrivateKey.generate, monotonic=lambda: 100.0)
    assert fresh.enroll(_code(), HUB, 200.0)
    assert in_time.timeouts == [hublink.CALL_TIMEOUT_S]
    assert not fresh.enroll(_code(), HUB, 100.0)  # no time left: nothing is sent
    assert len(in_time.calls) == 1


def test_a_code_that_ended_is_refused() -> None:
    link = _link(Hub(OK))
    with pytest.raises(ValueError, match="code_expired"):
        link.take(_code(), HUB, NOW - 1)
    assert hublink.parse_time("2026-12-25T12:00:00.000Z") == NOW


# --- the HTTP call ---------------------------------------------------------------------------------------------------


PAGES_404 = {
    "/404/empty": (b"", "text/plain"),
    "/404/html": (b"<html><body>404 Not Found</body></html>", "text/html"),
    "/404/other": (b'{"error":"rate_limited"}', "application/json"),
    "/404/hub": (b'{"error":"not_found"}', "application/json"),
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        sent = json.loads(self.rfile.read(length))
        if self.path in PAGES_404:
            page, kind = PAGES_404[self.path]
            self.send_response(404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        status = 429 if sent.get("busy") else 200
        payload = json.dumps({"error": "rate_limited"} if status == 429 else {"echo": sent}).encode()
        self.send_response(status)
        if status == 429:
            self.send_header("Retry-After", "1")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        return


@pytest.fixture
def server() -> Iterator[str]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_http_call_reads_status_error_and_retry_after(server: str) -> None:
    assert hublink.http_post(f"{server}/x", {"a": 1}) == Answer(200, {"echo": {"a": 1}})
    busy = hublink.http_post(f"{server}/x", {"busy": True})
    assert (busy.status, busy.error, busy.retry_after) == (429, "rate_limited", 1.0)


def test_a_failure_of_the_network_is_status_0() -> None:
    assert hublink.http_post("http://127.0.0.1:9/v1/guest/health", {}) == Answer(0, None)


@pytest.mark.parametrize(
    ("path", "withdraws"),
    [("/empty", False), ("/html", False), ("/other", False), ("/hub", True)],
)
def test_only_the_hubs_own_404_body_over_http_withdraws(server: str, path: str, withdraws: bool) -> None:
    """Over the wire: an empty or HTML `404` and a JSON `404` with another code are no withdrawal; the hub's body for a
    path it has no route for (`{"error":"not_found"}`, `agent_hub.http.handlers.http_error`) is."""
    answer = hublink.http_post(f"{server}/404{path}", {})
    assert answer.status == 404
    assert hublink.withdrawn(answer) is withdraws


# --- the route of the control socket ---------------------------------------------------------------------------------

ORG_ID = "01a1ee56-5e00-7001-8f1b-340691d99f01"
WG_ID = "01a1ee56-5e00-7002-8f1b-340691d99f02"
UNREACHABLE = "http://127.0.0.1:9"
"""A hub that refuses every connection: the sign-in beside the answer fails at once and sends nothing anywhere."""


def _handed(expires_in: float) -> dict[str, str]:
    return {"code": _code(), "expires_at": hublink.format_time(time.time() + expires_in), "hub": UNREACHABLE}


def test_the_route_takes_a_code_at_once_and_keeps_one_link_per_process(
    control_client: ControlClient, context: ControlContext
) -> None:
    first = control_client.request("POST", "/v1/hub-link", _handed(600))
    assert (first.status, first.json()) == (200, {})
    made = context.hub_link
    assert isinstance(made, HubLink)
    again = control_client.request("POST", "/v1/hub-link", _handed(600))
    assert (again.status, again.json()) == (200, {})
    assert context.hub_link is made


def test_the_route_refuses_a_code_that_ended_and_a_body_outside_the_contract(
    control_client: ControlClient, context: ControlContext
) -> None:
    ended = control_client.request("POST", "/v1/hub-link", _handed(-60))
    assert (ended.status, ended.json()) == (400, {"error": "request_invalid"})
    with_path = {**_handed(600), "hub": f"{UNREACHABLE}/v1/guest/enroll"}
    assert control_client.request("POST", "/v1/hub-link", with_path).status == 400
    assert control_client.request("POST", "/v1/hub-link", {"hub": UNREACHABLE}).status == 400


def test_the_link_stops_with_the_control_process(context: ControlContext) -> None:
    made = hub_link_routes.linker(context)
    assert hub_link_routes.linker(context) is made
    context.close()
    signing_in = made.take(_code(), UNREACHABLE, time.time() + 600)
    signing_in.join(5)
    assert not signing_in.is_alive()
    assert (made.link, made.report()) == (None, None)  # stopped before any sign-in: no link, nothing sent


def test_the_reported_health_is_the_runners_own_check(control_client: ControlClient, context: ControlContext) -> None:
    made = hub_link_routes.linker(context)
    unassigned = made.healthy()
    body = {"vm_id": "vm-0a1b2c3d", "org_id": ORG_ID, "wg_id": WG_ID}
    assert control_client.request("POST", "/v1/assign", body).status == 200
    assigned = made.healthy()
    context.state.mark_broken()
    assert (unassigned, assigned, made.healthy()) == (False, True, False)


# --- the parts beside the calls --------------------------------------------------------------------------------------


def test_a_retry_after_and_a_body_that_cannot_be_read_are_none() -> None:
    assert hublink._retry_after("soon") is None
    assert [hublink._retry_after(text) for text in ("-3", "1.5", "nan", "inf", "", "\u0663", None)] == [None] * 7
    assert (hublink._retry_after(" 7 "), hublink._retry_after("0")) == (7.0, 0.0)
    assert hublink._parsed(b"not json") is None
    assert hublink._parsed(b"[1]") is None


def test_the_uptime_is_0_when_the_kernels_file_cannot_be_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    uptime = tmp_path / "uptime"
    monkeypatch.setattr(hublink, "UPTIME_FILE", str(uptime))
    assert hublink.uptime_s() == 0
    uptime.write_text("1234.56 99.0\n", encoding="ascii")
    assert hublink.uptime_s() == 1234


def test_key_revoked_for_a_link_replaced_meanwhile_keeps_the_new_one() -> None:
    other = "01930028-0000-7000-8000-0000000000e2"
    hub = Hub(OK)
    link = _enrolled(hub)

    def post(url: str, body: dict[str, Any], timeout: float) -> Answer:
        hub.calls.append((url, body))
        if url.endswith("/v1/guest/enroll"):
            return Answer(200, {"link": other, "report_s": 30})
        assert link.enroll(_code(), HUB, link.monotonic() + 5)  # a new link signs in while the report is on its way
        return Answer(401, {"error": "key_revoked"})

    link.post = post
    assert link.report() == 401
    assert link.link == other


def test_a_failed_report_never_ends_the_reports(capsys: pytest.CaptureFixture[str]) -> None:
    failed = threading.Event()
    reports: list[str] = []

    def post(url: str, body: dict[str, Any], timeout: float) -> Answer:
        if url.endswith("/v1/guest/enroll"):
            return OK
        reports.append(url)
        if len(reports) >= 2:
            failed.set()
        raise RuntimeError("broken")

    link = HubLink(lambda: True, post=post, new_key=Ed25519PrivateKey.generate, wall=lambda: NOW, uptime=lambda: 42)
    assert link.enroll(_code(), HUB, link.monotonic() + 5)
    link.report_s = 0  # no wait between the reports: the test ends at once
    thread = threading.Thread(target=link._report_loop)
    thread.start()
    assert failed.wait(5)
    link.stop()
    thread.join(5)
    assert not thread.is_alive()
    assert "report_failed error=RuntimeError" in capsys.readouterr().err
