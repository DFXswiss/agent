"""U-IMG-guestlink (ML-06, first part): the guest's own link to the hub in the work image
(`images/workvm/files/usr/local/sbin/workvm-guestlink`) signs exactly what the hub checks, answers the device's ask like
`workvm-job list` whatever its sign-in did, signs in with each code the device hands it and replaces a kept link only
after that sign-in succeeded, reports in a loop that survives failures and ends - removing the ended link - when the
hub ended the link, and the image installs it with a unit that starts only in a VM that holds a link.

The program is imported from its path and runs its real code: its key is made and used by the real `openssl`
(`genpkey`, `pkey`, `pkeyutl -rawin`), every program runs through its real `run`, the job helper is a real script, and
the requests are built and parsed by its real `post` with `urllib`. Only the outer boundary is replaced (Review 2 of
#2235, fix 7): the HTTP transport (`urllib.request.urlopen`, `Transport`), `systemctl`, the process replacement of
`os.execv` and the program's own waits (its `pause`, never the process-wide `time.sleep`, which the waits of the
programs it runs use as well); the signatures are checked with the hub's own texts and an Ed25519
verification of the public key the program sent.
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import time
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_hub.guestlink import store
from agent_hub.guestlink.models import EnrollRequest, HealthRequest

WORKVM = Path(__file__).resolve().parents[3] / "images" / "workvm"
PROGRAM = WORKVM / "files" / "usr" / "local" / "sbin" / "workvm-guestlink"
UNIT = WORKVM / "files" / "etc" / "systemd" / "system" / "workvm-guestlink.service"
CODE = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
LINK = "01930028-0000-7000-8000-0000000000e1"
LINK_2 = "01930028-0000-7000-8000-0000000000e2"
"""A newer link of the same VM: a later sign-in's."""
HUB = "https://agent.example.org"
OPENSSL = shutil.which("openssl")
needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="the work image's openssl is not installed here")


def _b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load() -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_guestlink", str(PROGRAM))
    spec = importlib.util.spec_from_loader("workvm_guestlink", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Answer:
    """One answer of the transport: its body, read as `urlopen`'s answer is."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> Answer:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, limit: int = -1) -> bytes:
        return self.body if limit < 0 else self.body[:limit]


class Transport:
    """`urllib.request.urlopen` at the outer boundary: records every request and answers from `answers` per path - a
    dict as JSON, bytes as they are, an exception raised. The record is a file (`log`), so the requests the sign-in's
    child process makes are seen by the test's process too."""

    def __init__(self, log: Path) -> None:
        self.log = log
        self.answers: dict[str, list[Any]] = {}
        self.on_request: Callable[[float], None] | None = None
        """Called with each request's timeout before it is answered (a fake clock the request moves on)."""

    def _records(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    @property
    def requests(self) -> list[tuple[str, str, dict[str, str], bytes]]:
        return [
            (item["method"], item["url"], item["headers"], item["data"].encode("utf-8")) for item in self._records()
        ]

    @property
    def timeouts(self) -> list[float]:
        return [item["timeout"] for item in self._records()]

    @property
    def pids(self) -> list[int]:
        """The process of each request: the sign-in's child, or the test's process for a report."""
        return [item["pid"] for item in self._records()]

    def __call__(self, request: Any, timeout: float) -> Answer:
        assert 0 < timeout <= 10  # every request has its bound (`CALL_SECONDS`, or the time a deadline leaves)
        record = {
            "method": request.get_method(),
            "url": request.full_url,
            "headers": dict(request.header_items()),
            "data": request.data.decode("utf-8"),
            "timeout": timeout,
            "pid": os.getpid(),
        }
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        if self.on_request is not None:
            self.on_request(timeout)
        path = request.full_url.removeprefix(HUB)
        answer = self.answers[path].pop(0) if len(self.answers[path]) > 1 else self.answers[path][0]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, Answer):
            return answer
        return Answer(answer if isinstance(answer, bytes) else json.dumps(answer).encode("utf-8"))

    def bodies(self, path: str) -> list[dict[str, Any]]:
        return [json.loads(data) for _method, url, _headers, data in self.requests if url == HUB + path]


def refusal(status: int, code: str, retry_after: int | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(HUB, status, code, headers, io.BytesIO(json.dumps({"error": code}).encode()))


class Guest:
    """The program with its state in a temporary directory, a real job helper script and the replaced boundary."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, helper: str = "[]") -> None:
        program = load()
        state = tmp / "state"
        for name, value in (
            ("STATE", str(state)),
            ("KEY", str(state / "key.pem")),
            ("LINK", str(state / "link.json")),
            ("SEQ", str(state / "seq")),
        ):
            monkeypatch.setattr(program, name, value)
        self.helper = tmp / "workvm-job"
        self.set_helper(helper)
        monkeypatch.setattr(program, "HELPER", str(self.helper))
        self.transport = Transport(tmp / "requests.jsonl")
        self.transport.answers = {
            "/v1/guest/enroll": [{"link": LINK, "report_s": 30}],
            "/v1/guest/health": [{"report_s": 30}],
        }
        monkeypatch.setattr(program.urllib.request, "urlopen", self.transport)
        self.started: list[list[str]] = []
        self.unit_answer: int | BaseException = 0
        """What `systemctl` answers: its exit code, or the exception its run raises."""
        self.signer: Callable[[list[str], tuple[int, ...]], Any] | None = None
        """A stand-in of `openssl pkeyutl` (the signing step), run with the descriptors the program hands it."""
        real_run: Callable[..., Any] = program.run

        def run(
            argv: list[str], data: bytes | None = None, seconds: float = program.CALL_SECONDS, fds: tuple[int, ...] = ()
        ) -> Any:
            if argv[0] == "systemctl":  # systemd at the outer boundary
                self.started.append(argv)
                if isinstance(self.unit_answer, BaseException):
                    raise self.unit_answer
                return program.subprocess.CompletedProcess(argv, self.unit_answer, b"", b"")
            if self.signer is not None and "pkeyutl" in argv:
                return self.signer(argv, fds)
            return real_run(argv, data, seconds, fds)

        monkeypatch.setattr(program, "run", run)
        self.executed: list[list[str]] = []
        monkeypatch.setattr(program.os, "execv", lambda _path, argv: self.executed.append(argv))
        self.program, self.state, self.monkeypatch = program, state, monkeypatch

    def set_helper(self, script: str, code: int = 0) -> None:
        """The job helper as a real program: prints `script` and ends with `code`."""
        self.helper.write_text(f"#!/bin/sh\nprintf '%s' '{script}'\nexit {code}\n", encoding="ascii")
        self.helper.chmod(0o755)

    def ask(self, stdin: bytes) -> None:
        """The device's one ask `workvm-guestlink link` with `stdin`."""
        self.monkeypatch.setattr(self.program.sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin)))
        self.program.cmd_link()

    def public_key(self) -> Ed25519PublicKey:
        [body] = self.transport.bodies("/v1/guest/enroll")
        return Ed25519PublicKey.from_public_bytes(_b64u_decode(body["public_key"]))


@pytest.fixture
def guest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Guest:
    return Guest(tmp_path, monkeypatch)


GRANT = json.dumps({"hub": HUB, "code": CODE}).encode()
LONG_HUB = "https://" + "a" * 249
"""An origin of the contract's form one character longer than its `maxLength` of 256."""


@needs_openssl
def test_the_ask_signs_in_with_a_real_key_starts_the_unit_and_answers_like_the_helper(guest: Guest) -> None:
    guest.ask(GRANT)
    [(method, url, headers, data)] = guest.transport.requests
    assert (method, url, headers["Content-type"]) == ("POST", HUB + "/v1/guest/enroll", "application/json")
    assert b" " not in data  # compact JSON, as the hub's contract shows it
    request = EnrollRequest.model_validate(json.loads(data))
    guest.public_key().verify(_b64u_decode(request.proof), store.enroll_text(request.code, request.public_key))
    kept = json.loads((guest.state / "link.json").read_text(encoding="utf-8"))
    assert kept == {"hub": HUB, "link": LINK, "report_s": 30}
    assert (guest.state / "key.pem").stat().st_mode & 0o077 == 0  # the key is the VM's root's alone
    assert guest.started == [["systemctl", "restart", "--no-block", "workvm-guestlink.service"]]
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
def test_a_code_signs_in_also_with_a_kept_link_and_replaces_it_only_after_the_sign_in_succeeded(
    guest: Guest, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review 1 of #2336 at aa314625, defect 1: the device hands a code only on the hub's word that the VM has no
    enrolled link the hub still names, so a kept link does not stop the sign-in. A refused sign-in keeps the kept link
    as it was and starts its reports; one that succeeds replaces it with the new link and restarts the reports with
    it. Every sign-in uses the VM's one key."""
    guest.ask(GRANT)
    path = guest.state / "link.json"
    kept = path.read_text(encoding="utf-8")
    guest.transport.answers["/v1/guest/enroll"] = [refusal(404, "not_found")]
    guest.ask(GRANT)  # the hub refuses: the kept link stays
    assert path.read_text(encoding="utf-8") == kept
    assert "workvm-guestlink: link_failed error=HTTPError" in capsys.readouterr().err
    guest.transport.answers["/v1/guest/enroll"] = [{"link": LINK_2, "report_s": 30}]
    guest.ask(GRANT)  # the hub takes it: the new link replaces the kept one
    assert json.loads(path.read_text(encoding="utf-8")) == {"hub": HUB, "link": LINK_2, "report_s": 30}
    unit = ["--no-block", "workvm-guestlink.service"]
    assert guest.started == [["systemctl", action, *unit] for action in ("restart", "start", "restart")]
    assert guest.executed == [[str(guest.helper), "list"]] * 3
    sign_ins = guest.transport.bodies("/v1/guest/enroll")
    assert len(sign_ins) == 3
    assert len({body["public_key"] for body in sign_ins}) == 1


@needs_openssl
@pytest.mark.parametrize(
    "answer",
    [
        b"[]",
        b"not json",
        {"link": LINK},
        {"link": LINK, "report_s": 0},
        {"link": LINK, "report_s": True},
        {"link": LINK, "report_s": 45},
        {"link": LINK, "report_s": 45.0},
        {"link": "x", "report_s": 30},
        {"link": LINK.upper(), "report_s": 30},
        {"link": LINK + "\n", "report_s": 30},
        {"report_s": 30},
        {"link": LINK, "report_s": 30, "more": 1},
        refusal(404, "not_found"),
    ],
    ids=[
        "no-object",
        "no-json",
        "no-period",
        "zero-period",
        "boolean-period",
        "period-outside-the-contract",
        "float-period-outside-the-contract",
        "link-no-uuid",
        "link-upper-case",
        "link-with-a-trailing-newline",
        "no-link",
        "extra-field",
        "refused",
    ],
)
def test_a_sign_in_the_hub_does_not_answer_right_still_answers_the_ask(
    guest: Guest, capsys: pytest.CaptureFixture[str], answer: Any
) -> None:
    """An answer of the sign-in outside its contract (`guest-enroll.response.json`: exactly a UUIDv7 `link` and
    `report_s` 30; Review 2 of #2235 at 94bde651) keeps no link, says so, and the helper answers the ask."""
    guest.transport.answers["/v1/guest/enroll"] = [answer]
    guest.ask(GRANT)
    assert not (guest.state / "link.json").exists()
    assert guest.started == []
    assert guest.executed == [[str(guest.helper), "list"]]
    assert "workvm-guestlink: link_failed error=" in capsys.readouterr().err


def _contract(name: str) -> dict[str, Any]:
    found = json.loads((WORKVM.parents[1] / "contracts" / name).read_text(encoding="utf-8"))
    assert isinstance(found, dict)
    return found


def test_the_guests_forms_of_the_hubs_answers_are_the_contracts(guest: Guest) -> None:
    """Review 2 of #2235 at 94bde651: the guest's copy of what it checks in the hub's answers (`REPORT_S`,
    `ENROLL_FIELDS`, `HEALTH_FIELDS`, `LINK_RE`) is tied to the contracts here, so it decides no period of its own and a
    change of a contract fails this test."""
    enroll = _contract("api/guest-enroll.response.json")
    health = _contract("api/guest-health.response.json")
    assert enroll["properties"]["report_s"] == health["properties"]["report_s"] == {"const": guest.program.REPORT_S}
    assert frozenset(enroll["properties"]) == frozenset(enroll["required"]) == guest.program.ENROLL_FIELDS
    assert frozenset(health["properties"]) == frozenset(health["required"]) == guest.program.HEALTH_FIELDS
    assert enroll["additionalProperties"] is False
    assert health["additionalProperties"] is False
    assert enroll["properties"]["link"] == {"$ref": "../common.json#/$defs/uuid"}
    assert _contract("common.json")["$defs"]["uuid"]["pattern"] == guest.program.LINK_RE.pattern
    assert store.REPORT_S == guest.program.REPORT_S  # the hub answers the one value the contract allows
    hub = _contract("api/device-guest-link.response.json")["properties"]["hub"]
    assert hub["pattern"] == guest.program.HUB_RE.pattern
    assert hub["maxLength"] == guest.program.HUB_LENGTH


def test_a_hub_of_the_contracts_greatest_length_is_taken_and_a_longer_one_refused(guest: Guest) -> None:
    """Review 2 of #2336 at 96e306d8, defect 5: an origin is taken up to the contract's `maxLength` of 256 characters,
    in a grant and in a kept link alike, and refused one character beyond it."""
    longest = LONG_HUB[:-1]
    assert len(longest) == guest.program.HUB_LENGTH
    assert guest.program._hub_valid(longest)
    assert not guest.program._hub_valid(LONG_HUB)
    assert guest.program._link_valid({"hub": longest, "link": LINK, "report_s": 30})
    assert not guest.program._link_valid({"hub": LONG_HUB, "link": LINK, "report_s": 30})


@pytest.mark.parametrize(
    "stdin",
    [
        b'{"hub": "https://agent.example.org/path", "code": "x"}',
        json.dumps({"hub": LONG_HUB, "code": CODE}).encode(),
        json.dumps({"hub": HUB + "\n", "code": CODE}).encode(),
        json.dumps({"hub": HUB, "code": CODE + "\n"}).encode(),
        b"not json",
        b"",
        b"[]",
    ],
    ids=[
        "hub-with-path",
        "hub-longer-than-the-contract",
        "hub-with-a-trailing-newline",
        "code-with-a-trailing-newline",
        "no-json",
        "empty",
        "no-object",
    ],
)
def test_an_ask_without_a_valid_grant_signs_in_nothing(guest: Guest, stdin: bytes) -> None:
    guest.ask(stdin)
    assert guest.transport.requests == []
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
def test_a_report_is_signed_over_the_hubs_text_and_numbered_across_restarts(guest: Guest) -> None:
    guest.set_helper('[{"state":"running"},{"state":"exited"},{"state":"running"}]')
    guest.ask(GRANT)
    link = json.loads((guest.state / "link.json").read_text(encoding="utf-8"))
    assert guest.program.report(link, link["report_s"]) == 30
    restarted = load()  # a new process of the unit reads the number kept in the state
    for name in ("STATE", "KEY", "LINK", "SEQ", "HELPER", "run", "sign", "public_key"):
        guest.monkeypatch.setattr(restarted, name, getattr(guest.program, name))
    guest.monkeypatch.setattr(restarted.urllib.request, "urlopen", guest.transport)
    guest.transport.answers["/v1/guest/health"] = [{"report_s": 30.0}]  # the contract's 30 as a JSON number
    assert restarted.report(link, link["report_s"]) == 30  # the hub's period
    reports = guest.transport.bodies("/v1/guest/health")
    assert [body["seq"] for body in reports] == [1, 2]
    for body in reports:
        request = HealthRequest.model_validate(body)
        guest.public_key().verify(_b64u_decode(request.sig), store.health_text(request))
        assert (request.helper_ok, request.jobs_running) == (True, 2)


@needs_openssl
@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"report_s": 0},
        {"report_s": True},
        {"report_s": "45"},
        {"report_s": 45.0},
        {"report_s": 45},
        {"report_s": 20},
        {"report_s": 30, "more": 1},
    ],
    ids=["missing", "zero", "boolean", "text", "float", "longer", "shorter", "extra-field"],
)
def test_a_report_answer_outside_its_contract_keeps_the_hubs_last_period_and_says_so(
    guest: Guest, capsys: pytest.CaptureFixture[str], answer: dict[str, object]
) -> None:
    """Review 2 of #2235 at fb6ceffa and 94bde651 (E-76, ADR-820 §4 and §5): the contract allows exactly `report_s` 30
    and no other field; an answer outside it - no period, another value, also a longer or shorter one, or an added
    field - keeps the period the hub named last (passed in by the loop) and says so as `decision_missing` instead of
    taking it silently."""
    guest.ask(GRANT)
    link = json.loads((guest.state / "link.json").read_text(encoding="utf-8"))
    capsys.readouterr()
    guest.transport.answers["/v1/guest/health"] = [answer]
    assert guest.program.report(link, 30) == 30
    assert "workvm-guestlink: report_s_unreadable cause=decision_missing" in capsys.readouterr().err


@needs_openssl
@pytest.mark.parametrize(
    ("script", "code"),
    [("[]", 1), ("not json", 0), ('{"state":"running"}', 0)],
    ids=["helper-fails", "helper-no-json", "helper-no-list"],
)
def test_a_helper_that_does_not_answer_is_reported_so(guest: Guest, script: str, code: int) -> None:
    guest.ask(GRANT)
    guest.set_helper(script, code)
    link = json.loads((guest.state / "link.json").read_text(encoding="utf-8"))
    guest.program.report(link, 30)
    [body] = guest.transport.bodies("/v1/guest/health")
    assert (body["helper_ok"], body["jobs_running"]) == (False, 0)


@needs_openssl
def test_the_report_loop_survives_failures_and_ends_when_the_hub_ended_the_link(
    guest: Guest, capsys: pytest.CaptureFixture[str]
) -> None:
    guest.ask(GRANT)
    guest.transport.answers["/v1/guest/health"] = [
        urllib.error.URLError("unreachable"),
        refusal(503, "unavailable"),
        b"not json",
        {"report_s": 20},
        refusal(401, "signature_invalid"),
        refusal(401, "key_revoked"),
    ]
    slept: list[int] = []
    guest.monkeypatch.setattr(guest.program, "pause", slept.append)
    guest.program.cmd_report()  # returns: the hub ended the link
    assert len(guest.transport.bodies("/v1/guest/health")) == 6
    # the period the hub named last, also after a failure and after an answer outside the contract (Review 2 of #2235
    # at 94bde651: 20 is no `report_s` the contract allows, so the guest keeps 30 and says so)
    assert slept == [30, 30, 30, 30, 30]
    errors = capsys.readouterr().err
    assert "report_s_unreadable cause=decision_missing" in errors
    assert "report_failed error=URLError" in errors
    assert "report_failed status=503" in errors
    assert "report_failed error=JSONDecodeError" in errors
    assert "report_failed status=401" in errors
    assert errors.strip().endswith("workvm-guestlink: link_ended")
    assert not (guest.state / "link.json").exists()  # the ended link is not kept


@needs_openssl
def test_an_ended_link_is_removed_and_one_a_newer_sign_in_wrote_stays(guest: Guest) -> None:
    """Review 1 of #2336 at aa314625, defect 1: when the hub answers that the link ended, the loop removes `link.json`
    while it still names that link, so the VM holds no ended link (its unit starts at no boot) and the next code signs
    it in anew; a link a newer sign-in wrote while the last report was sent stays."""
    path = guest.state / "link.json"
    newer = json.dumps({"hub": HUB, "link": LINK_2, "report_s": 30})
    guest.ask(GRANT)
    guest.transport.answers["/v1/guest/health"] = [refusal(401, "key_revoked")]
    guest.monkeypatch.setattr(guest.program, "pause", lambda _seconds: None)
    guest.program.cmd_report()
    assert not path.exists()
    guest.ask(GRANT)  # the next code signs the VM in anew
    assert json.loads(path.read_text(encoding="utf-8"))["link"] == LINK

    def signed_in_meanwhile(_timeout: float) -> None:
        path.write_text(newer, encoding="utf-8")

    guest.transport.on_request = signed_in_meanwhile
    # a fresh refusal: the first report read the body of the one before, as a real answer is read once
    guest.transport.answers["/v1/guest/health"] = [refusal(401, "key_revoked")]
    guest.program.cmd_report()  # the report of the old link is answered `key_revoked` after the newer link was written
    assert path.read_text(encoding="utf-8") == newer


def _removed(path: Path) -> None:
    path.unlink()


def _unreadable(path: Path) -> None:
    path.write_text("{", encoding="utf-8")


def _directory(path: Path) -> None:
    path.unlink()
    path.mkdir()


@needs_openssl
@pytest.mark.parametrize(
    ("meanwhile", "line", "stays"),
    [
        (_removed, "workvm-guestlink: link_gone", False),
        (_unreadable, "workvm-guestlink: link_kept error=JSONDecodeError", True),
        (_directory, "workvm-guestlink: link_kept error=IsADirectoryError", True),
    ],
    ids=["gone", "no-json", "no-file"],
)
def test_a_kept_link_gone_or_unreadable_at_its_end_is_said_and_the_reports_still_end(
    guest: Guest, capsys: pytest.CaptureFixture[str], meanwhile: Callable[[Path], None], line: str, stays: bool
) -> None:
    """Review 2 of #2336 at 245e78c6, defect 6: while the last report is sent, the kept link is removed or replaced by
    something that cannot be read. Its removal for the hub's `key_revoked` says so in one line - nothing is removed
    that cannot be read, the unit's next start does that (`_kept_link`) - and the reports end all the same, without
    a further report or wait."""
    path = guest.state / "link.json"
    guest.ask(GRANT)
    capsys.readouterr()
    guest.transport.on_request = lambda _timeout: meanwhile(path)
    guest.transport.answers["/v1/guest/health"] = [refusal(401, "key_revoked")]
    slept: list[int] = []
    guest.monkeypatch.setattr(guest.program, "pause", slept.append)
    guest.program.cmd_report()  # returns: the hub ended the link
    errors = capsys.readouterr().err.strip().splitlines()
    assert errors == [line, "workvm-guestlink: link_ended"]
    assert len(guest.transport.bodies("/v1/guest/health")) == 1
    assert slept == []
    assert path.exists() is stays


@needs_openssl
@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (1, "workvm-guestlink: unit_failed status=1"),
        (subprocess.TimeoutExpired(["systemctl"], 2.0), "workvm-guestlink: unit_failed error=TimeoutExpired"),
        (FileNotFoundError("systemctl"), "workvm-guestlink: unit_failed error=FileNotFoundError"),
    ],
    ids=["refused", "no-end-in-time", "no-systemctl"],
)
def test_a_unit_that_does_not_start_is_said_and_the_ask_is_still_answered_like_the_helper(
    guest: Guest, capsys: pytest.CaptureFixture[str], answer: int | BaseException, line: str
) -> None:
    """Review 2 of #2336 at 245e78c6, defect 6: `systemctl` refuses the start of the reports (an exit code other than
    0), does not end in time or cannot be run. The program says so in one line, keeps the link it wrote and answers
    the ask like the job helper all the same."""
    guest.unit_answer = answer
    guest.ask(GRANT)
    assert line in capsys.readouterr().err.splitlines()
    assert json.loads((guest.state / "link.json").read_text(encoding="utf-8"))["link"] == LINK
    assert guest.started == [["systemctl", "restart", "--no-block", "workvm-guestlink.service"]]
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
@pytest.mark.parametrize(
    "kept",
    [{"report_s": 45}, {"report_s": 0}, {"hub": HUB + "/path"}, {"hub": LONG_HUB}, {"link": LINK + "\n"}, None],
    ids=["older-period", "zero-period", "hub-with-path", "hub-too-long", "link-with-a-trailing-newline", "no-json"],
)
def test_a_restart_with_a_kept_link_outside_its_form_reports_nothing_and_says_so(
    guest: Guest, capsys: pytest.CaptureFixture[str], kept: dict[str, object] | None
) -> None:
    """Review 2 of #2336 at 5bf70206, defect 4: an older image kept any positive period in `link.json`; after a restart
    the loop checks the kept link as a fresh one. One outside that form (here an older period, and siblings: another
    hub - also one longer than the contract's 256 characters (defect 5 at 96e306d8) -, link or no JSON) sends no report,
    sleeps no period of its own, says so and is removed, so the VM signs in again with the next code its device hands
    it once the hub names no enrolled link of it."""
    guest.ask(GRANT)
    path = guest.state / "link.json"
    link = json.loads(path.read_text(encoding="utf-8"))
    path.write_text("not json" if kept is None else json.dumps({**link, **kept}), encoding="utf-8")
    capsys.readouterr()
    slept: list[int] = []
    guest.monkeypatch.setattr(guest.program, "pause", slept.append)
    guest.program.cmd_report()
    assert guest.transport.bodies("/v1/guest/health") == []
    assert slept == []
    assert not path.exists()
    assert "workvm-guestlink: link_unreadable cause=decision_missing" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("entry", "lines"),
    [
        (
            "link.json",
            [
                "workvm-guestlink: link_unreadable cause=decision_missing",
                "workvm-guestlink: link_kept error=IsADirectoryError",
            ],
        ),
        (".link.lock", ["workvm-guestlink: link_kept error=IsADirectoryError"]),
    ],
    ids=["link-is-a-directory", "lock-is-a-directory"],
)
def test_a_kept_link_or_lock_that_cannot_be_removed_or_taken_is_said_and_the_unit_ends_without_failure(
    guest: Guest, capsys: pytest.CaptureFixture[str], entry: str, lines: list[str]
) -> None:
    """Review 2 of #2336 at 1f3ca7a4, defect 2: a directory in the place of `link.json` cannot be removed, and one in
    the place of the lock file cannot be taken. The unit's start says so in one line, sends no report, sleeps no
    period and returns without an error, so the unit ends without failure and does not start again every 30 s; the
    directory and what it holds stay, as nothing is removed recursively."""
    guest.state.mkdir()
    (guest.state / "link.json").write_text(json.dumps({"hub": HUB, "link": LINK, "report_s": 30}), encoding="utf-8")
    (guest.state / entry).unlink(missing_ok=True)
    inside = guest.state / entry / "inside"
    inside.mkdir(parents=True)
    slept: list[int] = []
    guest.monkeypatch.setattr(guest.program, "pause", slept.append)
    guest.program.cmd_report()  # returns: no exception, so the unit does not fail
    assert capsys.readouterr().err.splitlines() == lines
    assert guest.transport.bodies("/v1/guest/health") == []
    assert slept == []
    assert inside.is_dir()
    assert (guest.state / "link.json").exists()


class Unreadable(io.BytesIO):
    """The body of a refusal that cannot be read (the connection broke)."""

    def read(self, size: int | None = -1) -> bytes:
        raise OSError("connection reset")


@needs_openssl
@pytest.mark.parametrize(
    "body",
    [io.BytesIO(b"not json"), io.BytesIO(b"[]"), io.BytesIO(b'{"error": 5}'), io.BytesIO(b""), Unreadable()],
    ids=["no-json", "no-object", "no-code", "empty", "unreadable"],
)
def test_only_a_readable_key_revoked_stops_the_reports(
    guest: Guest, capsys: pytest.CaptureFixture[str], body: io.BytesIO
) -> None:
    """Fix 5 of Review 2, second pass: a `401` whose body is malformed, names no code or cannot be read is one failed
    report like any other; only a readable `key_revoked` ends the loop."""
    guest.ask(GRANT)
    guest.transport.answers["/v1/guest/health"] = [
        urllib.error.HTTPError(HUB, 401, "refused", Message(), body),
        refusal(401, "key_revoked"),
    ]
    slept: list[int] = []
    guest.monkeypatch.setattr(guest.program, "pause", slept.append)
    guest.program.cmd_report()
    assert len(guest.transport.bodies("/v1/guest/health")) == 2
    assert slept == [30]
    errors = capsys.readouterr().err
    assert "report_failed status=401" in errors
    assert errors.strip().endswith("workvm-guestlink: link_ended")


def _corrupt_key(guest: Guest) -> None:
    guest.state.mkdir()
    (guest.state / "key.pem").write_text("not a key\n", encoding="ascii")


def _no_key_directory(guest: Guest) -> None:
    guest.monkeypatch.setattr(guest.program, "KEY", str(guest.state / "missing" / "key.pem"))


def _ed448_key(guest: Guest) -> None:
    assert OPENSSL is not None
    guest.state.mkdir()
    made = subprocess.run(
        [OPENSSL, "genpkey", "-algorithm", "ed448", "-out", str(guest.state / "key.pem")],
        capture_output=True,
        check=False,
    )
    assert made.returncode == 0, made.stderr


@needs_openssl
@pytest.mark.parametrize(
    ("prepare", "step"),
    [(_corrupt_key, "public_key"), (_no_key_directory, "genpkey"), (_ed448_key, "sign")],
    ids=["public-key-unreadable", "key-not-made", "sign-fails"],
)
def test_a_sign_in_whose_key_fails_still_answers_the_ask(
    guest: Guest, capsys: pytest.CaptureFixture[str], prepare: Callable[[Guest], None], step: str
) -> None:
    """Fix 5 of Review 2, second pass: the real `openssl` fails at each step of the sign-in - the public key cannot be
    read from a key file that is no key, the key cannot be made (its directory is missing), the signature is no
    Ed25519 signature (an Ed448 key) - and the device's ask is still answered by the job helper, no request sent."""
    prepare(guest)
    guest.ask(GRANT)
    assert guest.transport.requests == []
    assert not (guest.state / "link.json").exists()
    assert guest.started == []
    assert guest.executed == [[str(guest.helper), "list"]]
    assert f"link_failed error=RuntimeError {step}" in capsys.readouterr().err


class Clock:
    """A fake monotonic clock of the deadline the sign-in's steps count with: the requests and the waits move it on.
    It is kept in a file, so what the sign-in's child process did with it is seen by the test's process too; the
    supervision of the child keeps the real clock."""

    def __init__(self, guest: Guest) -> None:
        self.path = guest.state.parent / "clock.json"
        self._save(0.0, [])
        guest.monkeypatch.setattr(guest.program, "clock", lambda: self.now)
        guest.monkeypatch.setattr(guest.program, "pause", self.sleep)

    def _save(self, now: float, slept: list[float]) -> None:
        self.path.write_text(json.dumps({"now": now, "slept": slept}), encoding="utf-8")

    def _load(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        return found

    @property
    def now(self) -> float:
        return float(self._load()["now"])

    @now.setter
    def now(self, value: float) -> None:
        self._save(value, self.slept)

    @property
    def slept(self) -> list[float]:
        return [float(value) for value in self._load()["slept"]]

    def sleep(self, seconds: float) -> None:
        self._save(self.now + seconds, [*self.slept, seconds])


@needs_openssl
def test_a_sign_in_held_back_is_sent_again_after_the_hubs_delay_within_the_deadline(guest: Guest) -> None:
    """Fix 2 of Review 2, third pass: a `429` is sent again after exactly the wait its `Retry-After` names, each
    request bounded by the time the sign-in's one deadline leaves."""
    clock = Clock(guest)
    guest.transport.on_request = lambda _timeout: None  # the hub answers at once
    held = [refusal(429, "rate_limited", retry_after=2) for _ in range(2)]  # one answer per request, as a real hub's
    guest.transport.answers["/v1/guest/enroll"] = [*held, {"link": LINK, "report_s": 30}]
    guest.ask(GRANT)
    assert clock.slept == [2, 2]
    assert guest.transport.timeouts == [8.0, 6.0, 4.0]
    assert (guest.state / "link.json").exists()
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
def test_delayed_refusals_and_then_a_slow_hub_end_the_sign_in_at_its_deadline(
    guest: Guest, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fix 2 of Review 2, third pass: two refusals with a delay, then a hub that does not answer within the time left;
    the sign-in ends at its deadline (`ENROLL_DEADLINE_S`) and the job helper answers the ask, well within the
    device's 20 s."""
    clock = Clock(guest)

    def answered(timeout: float) -> None:
        clock.now += timeout if len(guest.transport.requests) == 3 else 0.5  # the third waits out its time

    guest.transport.on_request = answered
    held = [refusal(429, "rate_limited", retry_after=3) for _ in range(2)]  # one answer per request, as a real hub's
    guest.transport.answers["/v1/guest/enroll"] = [*held, urllib.error.URLError("timed out")]
    guest.ask(GRANT)
    assert clock.slept == [3, 3]
    assert guest.transport.timeouts == [8.0, 4.5, 1.0]
    assert clock.now == guest.program.ENROLL_DEADLINE_S < 20
    assert not (guest.state / "link.json").exists()
    assert guest.executed == [[str(guest.helper), "list"]]
    assert "link_failed error=URLError" in capsys.readouterr().err


@needs_openssl
def test_a_sign_in_whose_deadline_passed_between_two_steps_runs_no_further_step(
    guest: Guest, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Review 2 of #2235 at 94bde651 (the branch `deadline` of `Deadline.left`): reading the public key takes the whole
    deadline, so the next step's `left()` finds none left. Nothing is signed, no request is sent, no link is kept, the
    failure is noted as the deadline's and the job helper answers the ask."""
    clock = Clock(guest)
    _ed25519_key(guest)
    signed = tmp_path / "signed"

    def slow_public_key(_seconds: float = 10) -> bytes:
        clock.now = guest.program.ENROLL_DEADLINE_S  # the whole deadline is spent in this step
        return bytes(32)

    def signer(argv: list[str], _fds: tuple[int, ...]) -> Any:
        signed.write_text("signed", encoding="ascii")  # written by the sign-in's child, seen here
        return subprocess.CompletedProcess(argv, 0, bytes(64), b"")

    guest.monkeypatch.setattr(guest.program, "public_key", slow_public_key)
    guest.signer = signer
    guest.ask(GRANT)
    assert not signed.exists()  # the step after the deadline never ran
    assert guest.transport.requests == []
    assert not (guest.state / "link.json").exists()
    assert guest.started == []
    assert guest.executed == [[str(guest.helper), "list"]]
    assert "link_failed error=RuntimeError deadline" in capsys.readouterr().err


class Trickle(Answer):
    """An answer whose body comes one byte every 200 ms: each read of the socket makes progress, so no timeout of a
    single read would end it, and the whole body takes far longer than the sign-in's deadline."""

    def read(self, limit: int = -1) -> bytes:
        found = b""
        for byte in self.body[: limit if limit >= 0 else None]:
            time.sleep(0.2)
            found += bytes((byte,))
        return found


def _ed25519_key(guest: Guest) -> None:
    assert OPENSSL is not None
    guest.state.mkdir()
    made = subprocess.run(
        [OPENSSL, "genpkey", "-algorithm", "ed25519", "-out", str(guest.state / "key.pem")],
        capture_output=True,
        check=False,
    )
    assert made.returncode == 0, made.stderr


DEADLINE_S = 3.0
"""The sign-in's deadline in the real-time tests: room for the real `openssl` on a busy runner."""
MARGIN_S = 5.0
"""What a busy runner may add to the deadline and the program's grace to end the child (`END_GRACE_S`)."""


def _gone(pid: int) -> bool:
    """Whether process `pid` no longer runs: no entry in `/proc`, or a zombie only its new parent has to reap."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except FileNotFoundError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] == "Z"


def _supervised_ask(guest: Guest, capsys: pytest.CaptureFixture[str]) -> float:
    """The ask with the real-time deadline, the time it took, and what every ended sign-in leaves: no link, no
    temporary file, the helper answering, the failure noted as the deadline's."""
    guest.monkeypatch.setattr(guest.program, "ENROLL_DEADLINE_S", DEADLINE_S)
    started = time.monotonic()
    guest.ask(GRANT)
    took = time.monotonic() - started
    assert DEADLINE_S <= took < DEADLINE_S + guest.program.END_GRACE_S + MARGIN_S
    assert sorted(path.name for path in guest.state.iterdir()) == ["key.pem"]
    assert guest.started == []
    assert guest.executed == [[str(guest.helper), "list"]]
    assert "link_failed error=Expired deadline" in capsys.readouterr().err
    return took


@needs_openssl
@pytest.mark.parametrize("where", ["slow-answer", "mid-request"])
def test_a_sign_in_that_outlives_its_deadline_is_ended_and_the_helper_still_answers(
    guest: Guest, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    """Fix 1 of Review 2, fourth and fifth pass: the deadline bounds the elapsed time of the whole sign-in, which runs
    in a child process. A hub whose answer makes slow progress, and a request that hangs before its answer, both
    outlive the deadline: the child is ended and reaped, and the ask is answered as always."""
    _ed25519_key(guest)  # the key is there: the deadline is spent on the request
    body = json.dumps({"link": LINK, "report_s": 30}).encode()
    if where == "slow-answer":
        guest.transport.answers["/v1/guest/enroll"] = [Trickle(body)]
    else:
        guest.transport.on_request = lambda _timeout: time.sleep(600)
    _supervised_ask(guest, capsys)
    [child] = guest.transport.pids
    assert child != os.getpid()  # the request ran in the sign-in's child
    assert not Path(f"/proc/{child}").exists()  # ended and reaped by the program


@needs_openssl
def test_a_child_blocked_outside_the_interpreter_and_its_own_child_are_ended_at_the_deadline(
    guest: Guest, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fix 1 of Review 2, fifth pass: the sign-in blocks in a C-level read of a pipe that never gets data, after
    starting a program of its own - nothing returns to the interpreter, so only the supervision can end it. At the
    deadline the child and the program it started are ended, the child is reaped, nothing is kept and the helper
    answers within the device's bound."""
    _ed25519_key(guest)
    never, held_open = os.pipe()  # this process keeps the writing end: the read never ends by itself

    def blocked(_seconds: float = 10) -> bytes:
        (tmp_path / "child.pid").write_text(str(os.getpid()), encoding="ascii")
        program = subprocess.Popen(["sleep", "600"])
        (tmp_path / "grandchild.pid").write_text(str(program.pid), encoding="ascii")
        os.read(never, 1)
        return b""

    guest.monkeypatch.setattr(guest.program, "public_key", blocked)
    try:
        took = _supervised_ask(guest, capsys)
    finally:
        os.close(never)
        os.close(held_open)
    child = int((tmp_path / "child.pid").read_text(encoding="ascii"))
    grandchild = int((tmp_path / "grandchild.pid").read_text(encoding="ascii"))
    assert child != os.getpid()
    assert not Path(f"/proc/{child}").exists()  # ended and reaped by the program
    until = time.monotonic() + MARGIN_S
    while not _gone(grandchild) and time.monotonic() < until:
        time.sleep(0.05)
    assert _gone(grandchild)  # the program the child started went with its group
    assert took < 20  # the device's bound of the ask (`HEALTH_TIMEOUT`)
    assert guest.transport.requests == []


def _holding_the_code(root: Path) -> list[str]:
    """The files under `root` whose content holds the enrollment code."""
    return [str(path) for path in root.rglob("*") if path.is_file() and CODE.encode() in path.read_bytes()]


@needs_openssl
def test_the_code_is_in_no_file_when_the_sign_in_is_ended_while_it_signs(
    guest: Guest, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fix 1 of Review 2, sixth pass: the signing step has read the whole message, the code included, and then blocks;
    the sign-in is ended at its deadline in that state. The message went to the signing step as an anonymous memory
    file, so no file under the program's state holds the code afterwards."""
    _ed25519_key(guest)
    read = tmp_path / "message.read"

    def signer(argv: list[str], fds: tuple[int, ...]) -> Any:
        source = argv[argv.index("-in") + 1]
        script = 'cat "$0" > "$1" && exec sleep 600'
        return subprocess.run(["sh", "-c", script, source, str(read)], pass_fds=fds, check=False)

    guest.signer = signer
    _supervised_ask(guest, capsys)
    assert CODE.encode() in read.read_bytes()  # the signing step had the message when the sign-in was ended
    read.unlink()
    assert _holding_the_code(guest.state) == []


@needs_openssl
def test_a_leftover_file_of_an_earlier_sign_in_is_removed_after_every_sign_in(guest: Guest) -> None:
    """Fix 1 of Review 2, sixth pass, the second safeguard: a temporary file of the sign-in's prefix that an earlier
    version left in the state (with the code) is removed after the sign-in, whatever its end; the program's own
    temporary files take another prefix."""
    _ed25519_key(guest)
    (guest.state / "tmpk2ab9x").write_bytes(CODE.encode())
    guest.transport.answers["/v1/guest/enroll"] = [refusal(404, "not_found")]
    guest.ask(GRANT)
    assert sorted(path.name for path in guest.state.iterdir()) == ["key.pem"]
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
def test_a_child_that_ignores_sigterm_is_killed_after_the_grace_with_its_group(
    guest: Guest, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fix 2 of Review 2, sixth pass: the sign-in's child ignores `SIGTERM`, and so does the program it started (an
    ignored signal stays ignored across `exec`). After the grace the group gets `SIGKILL`, the child is reaped and
    nothing of its group stays."""
    guest.monkeypatch.setattr(guest.program, "END_GRACE_S", 0.5)
    _ed25519_key(guest)
    never, held_open = os.pipe()

    def stubborn(_seconds: float = 10) -> bytes:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        (tmp_path / "child.pid").write_text(str(os.getpid()), encoding="ascii")
        program = subprocess.Popen(["sleep", "600"])
        (tmp_path / "grandchild.pid").write_text(str(program.pid), encoding="ascii")
        os.read(never, 1)
        return b""

    guest.monkeypatch.setattr(guest.program, "public_key", stubborn)
    try:
        took = _supervised_ask(guest, capsys)
    finally:
        os.close(never)
        os.close(held_open)
    assert took >= DEADLINE_S + 0.5  # it outlived the grace: only `SIGKILL` ended it
    child = int((tmp_path / "child.pid").read_text(encoding="ascii"))
    grandchild = int((tmp_path / "grandchild.pid").read_text(encoding="ascii"))
    assert not Path(f"/proc/{child}").exists()
    until = time.monotonic() + MARGIN_S
    while not _gone(grandchild) and time.monotonic() < until:
        time.sleep(0.05)
    assert _gone(grandchild)


def _answering(raw: bytes) -> Callable[[int, int, Any], None]:
    """A sign-in child that hands back exactly `raw` and exits, in place of the program's `_child`."""

    def child(reader: int, writer: int, _work: Any) -> None:
        try:  # never back into the test: a write the program stopped reading fails, and the process ends here
            os.close(reader)
            data = raw
            while data:
                data = data[os.write(writer, data) :]
        finally:
            os._exit(0)

    return child


@needs_openssl
@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"kept": "{\\"hub\\": \\"https://agent.example.org\\", \\"li',
        b'{"other": 1}',
        b"[]",
        b'{"kept": 5}',
        b'{"kept": null}',
        b'{"kept": "{\\"hub\\": 5, \\"link\\": \\"x\\", \\"report_s\\": 30}"}',
        b'{"kept": "{\\"hub\\": \\"https://agent.example.org\\", \\"link\\": 7, \\"report_s\\": 30}"}',
        b'{"kept": "{\\"hub\\": \\"https://agent.example.org\\", \\"link\\": \\"x\\", \\"report_s\\": \\"30\\"}"}',
        json.dumps({"kept": json.dumps({"hub": HUB, "link": "x", "report_s": 30})}).encode(),
        json.dumps({"kept": json.dumps({"hub": HUB, "link": LINK, "report_s": 45})}).encode(),
        json.dumps({"kept": json.dumps({"hub": HUB, "link": LINK + "\n", "report_s": 30})}).encode(),
        json.dumps({"kept": json.dumps({"hub": HUB + "\n", "link": LINK, "report_s": 30})}).encode(),
        b'{"kept": "' + b"a" * 70_000 + b'"}',
        b"",
    ],
    ids=[
        "no-json",
        "truncated",
        "no-fields",
        "no-object",
        "kept-no-text",
        "kept-null",
        "hub-no-text",
        "link-no-text",
        "period-no-number",
        "link-no-uuid",
        "period-outside-the-contract",
        "link-with-a-trailing-newline",
        "hub-with-a-trailing-newline",
        "over-64-kib",
        "empty",
    ],
)
def test_an_answer_of_the_child_the_program_cannot_take_keeps_no_link(
    guest: Guest, capsys: pytest.CaptureFixture[str], raw: bytes
) -> None:
    """Fix 2 of Review 2, sixth pass: the program checks what the sign-in's child hands back. An answer that is no
    JSON, truncated, an object without the expected fields, of wrong types, longer than `ANSWER_LIMIT`, or empty from
    a child that exited is refused (`sign_in_answer`): no link, no temporary file, and the helper answers the ask."""
    _ed25519_key(guest)
    guest.monkeypatch.setattr(guest.program, "_child", _answering(raw))
    guest.ask(GRANT)
    assert sorted(path.name for path in guest.state.iterdir()) == ["key.pem"]
    assert guest.started == []
    assert guest.executed == [[str(guest.helper), "list"]]
    assert "link_failed error=RuntimeError sign_in_answer" in capsys.readouterr().err


@needs_openssl
@pytest.mark.parametrize(
    "held",
    [refusal(429, "rate_limited"), refusal(429, "rate_limited", retry_after=30), refusal(503, "unavailable", 1)],
    ids=["no-delay", "delay-past-the-deadline", "not-held"],
)
def test_a_refusal_without_a_delay_that_fits_is_not_sent_again(guest: Guest, held: urllib.error.HTTPError) -> None:
    """Fix 2 of Review 2, third pass: the hub decides the wait; a `429` without a `Retry-After`, one whose wait does
    not fit into the deadline, and any other refusal end the sign-in for this ask at once."""
    clock = Clock(guest)
    guest.transport.answers["/v1/guest/enroll"] = [held, {"link": LINK, "report_s": 30}]
    guest.ask(GRANT)
    assert len(guest.transport.requests) == 1
    assert clock.slept == []
    assert not (guest.state / "link.json").exists()
    assert guest.executed == [[str(guest.helper), "list"]]


@needs_openssl
def test_a_signing_failure_is_one_failed_report(guest: Guest) -> None:
    """Without a key (`openssl` refuses), `sign` fails and the report is not sent."""
    guest.state.mkdir()
    link = {"hub": HUB, "link": LINK, "report_s": 30}
    with pytest.raises(RuntimeError, match="sign"):
        guest.program.report(link, 30)
    assert guest.transport.requests == []


def test_the_programs_own_waits_sleep_exactly_the_seconds_asked(guest: Guest) -> None:
    """`pause` is the one place of the program's own waits (a sign-in's `Retry-After`, the report period) and sleeps
    exactly the seconds it is asked for; the other tests replace it rather than the process-wide `time.sleep`, which
    the waits of the programs it runs (`subprocess` polls a child it waits for with a time-out) use as well."""
    slept: list[float] = []
    guest.monkeypatch.setattr(guest.program.time, "sleep", slept.append)
    guest.program.pause(2.5)
    assert slept == [2.5]


def test_the_commands_are_dispatched_and_an_unknown_one_refused(guest: Guest, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(guest.program, "cmd_link", lambda: called.append("link"))
    monkeypatch.setattr(guest.program, "cmd_report", lambda: called.append("_report"))
    guest.program.main(["link"])
    guest.program.main(["_report"])
    assert called == ["link", "_report"]
    for argv in ([], ["report"], ["link", "x"]):
        with pytest.raises(SystemExit) as ended:
            guest.program.main(argv)
        assert ended.value.code == 2


def test_the_image_installs_the_program_and_a_unit_that_starts_only_with_a_link() -> None:
    provision = (WORKVM / "provision.sh").read_text(encoding="utf-8")
    assert 'install -m 0755 "$FILES/usr/local/sbin/workvm-guestlink" /usr/local/sbin/workvm-guestlink' in provision
    assert "install -d -m 0700 /var/lib/workvm-guestlink" in provision
    assert "systemctl enable workvm-guestlink.service" in provision
    unit = UNIT.read_text(encoding="utf-8")
    assert "ConditionPathExists=/var/lib/workvm-guestlink/link.json" in unit
    assert "Slice=workvm-control.slice" in unit
    assert "ExecStart=/usr/local/sbin/workvm-guestlink _report" in unit
    assert "Restart=on-failure" in unit  # bounded: while it is down the device asks the VM itself
    assert "RestartSec=30" in unit
    assert PROGRAM.stat().st_mode & 0o111
