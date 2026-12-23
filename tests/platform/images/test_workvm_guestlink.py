"""U-IMG-guestlink (ML-06, first part): the guest's own link to the hub in the work image
(`images/workvm/files/usr/local/sbin/workvm-guestlink`) signs exactly what the hub checks, answers the device's ask like
`workvm-job list` whatever its sign-in did, signs in once, and the image installs it with a unit that starts only in
a VM that holds a link.

The program is imported from its path; `openssl`, the hub and the job helper are replaced (`Calls`), so the tests run
as a normal user without a VM.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.guestlink import store
from agent_hub.guestlink.models import EnrollRequest, HealthRequest

WORKVM = Path(__file__).resolve().parents[3] / "images" / "workvm"
PROGRAM = WORKVM / "files" / "usr" / "local" / "sbin" / "workvm-guestlink"
UNIT = WORKVM / "files" / "etc" / "systemd" / "system" / "workvm-guestlink.service"
CODE = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
LINK = "01930028-0000-7000-8000-0000000000e1"


def load() -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_guestlink", str(PROGRAM))
    spec = importlib.util.spec_from_loader("workvm_guestlink", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Calls:
    """The program's key, its requests to the hub and its calls of the job helper, in memory."""

    def __init__(self, program: Any, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.posted: list[tuple[str, str, dict[str, Any]]] = []
        self.signed: list[bytes] = []
        self.answers: dict[str, dict[str, Any]] = {
            "/v1/guest/enroll": {"link": LINK, "report_s": 30},
            "/v1/guest/health": {"report_s": 30},
        }
        state = tmp / "state"
        for name, value in (
            ("STATE", str(state)),
            ("KEY", str(state / "key.pem")),
            ("LINK", str(state / "link.json")),
            ("SEQ", str(state / "seq")),
        ):
            monkeypatch.setattr(program, name, value)
        monkeypatch.setattr(program, "post", self.post)
        monkeypatch.setattr(program, "sign", self.sign)
        monkeypatch.setattr(program, "public_key", self.public_key)
        monkeypatch.setattr(program, "run", self.run)
        self.program, self.state = program, state

    def post(self, hub: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.posted.append((hub, path, body))
        return self.answers[path]

    def sign(self, text: bytes) -> bytes:
        self.signed.append(text)
        return self.key.sign(text)

    def public_key(self) -> bytes:
        return self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def run(self, argv: list[str], data: bytes | None = None, seconds: int = 10) -> Any:
        class Done:
            returncode = 0
            stdout = json.dumps([{"state": "running"}, {"state": "exited"}]).encode()

        if argv[:2] == ["openssl", "genpkey"]:
            Path(argv[-1]).write_text("key", encoding="ascii")
        return Done()


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Calls:
    return Calls(load(), tmp_path, monkeypatch)


def test_the_sign_in_is_the_body_the_hub_checks(calls: Calls) -> None:
    calls.program.enroll({"hub": "https://agent.example.org", "code": CODE})
    [(hub, path, body)] = calls.posted
    assert (hub, path) == ("https://agent.example.org", "/v1/guest/enroll")
    request = EnrollRequest.model_validate(body)
    assert calls.signed == [store.enroll_text(request.code, request.public_key)]
    assert json.loads((calls.state / "link.json").read_text(encoding="utf-8")) == {
        "hub": "https://agent.example.org",
        "link": LINK,
        "report_s": 30,
    }
    calls.program.enroll({"hub": "https://agent.example.org", "code": CODE})  # a VM that holds a link signs in no more
    assert len(calls.posted) == 1


def test_a_report_is_the_body_and_the_text_the_hub_checks(calls: Calls) -> None:
    calls.program.enroll({"hub": "https://agent.example.org", "code": CODE})
    link = json.loads((calls.state / "link.json").read_text(encoding="utf-8"))
    assert calls.program.report(link) == 30
    assert calls.program.report(link) == 30
    reports = [body for _hub, path, body in calls.posted if path == "/v1/guest/health"]
    assert [body["seq"] for body in reports] == [1, 2]  # kept in the state, so it rises across restarts
    for body, text in zip(reports, calls.signed[1:], strict=True):
        request = HealthRequest.model_validate(body)
        assert text == store.health_text(request)
        assert (request.helper_ok, request.jobs_running) == (True, 1)
    assert set(reports[0]) == set(HealthRequest.model_fields) - {"schema_"} | {"schema"}


@pytest.mark.parametrize(
    "stdin",
    [b'{"hub": "https://agent.example.org/path", "code": "x"}', b"not json", b"", b"[]"],
    ids=["hub-with-path", "no-json", "empty", "no-object"],
)
def test_the_ask_is_answered_like_the_job_helper_whatever_the_link_did(
    calls: Calls, monkeypatch: pytest.MonkeyPatch, stdin: bytes
) -> None:
    executed: list[list[str]] = []

    def execv(path: str, argv: list[str]) -> None:
        executed.append(argv)

    monkeypatch.setattr(calls.program.os, "execv", execv)
    monkeypatch.setattr(calls.program.sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    calls.program.cmd_link()
    assert executed == [["/usr/local/sbin/workvm-job", "list"]]
    assert calls.posted == []


def test_a_failed_sign_in_still_answers_the_ask(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[list[str]] = []

    def refused(hub: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        raise OSError("hub unreachable")

    monkeypatch.setattr(calls.program, "post", refused)
    monkeypatch.setattr(calls.program.os, "execv", lambda path, argv: executed.append(argv))
    stdin = json.dumps({"hub": "https://agent.example.org", "code": CODE}).encode()
    monkeypatch.setattr(calls.program.sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    calls.program.cmd_link()
    assert executed == [["/usr/local/sbin/workvm-job", "list"]]
    assert not (calls.state / "link.json").exists()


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
