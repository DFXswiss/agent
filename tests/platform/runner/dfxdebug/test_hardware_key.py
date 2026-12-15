"""ADR-1252: the PIV hardware-key proof of the platform's Debug account against a double of the DFX API.

A real `ssh-agent` with a software Ed25519 key stands in for the YubiKey's slot 9a; the double verifies every SSH
signature with `ssh-keygen -Y verify` against the registered key, in the namespace of the purpose, as the backend does
(DFXswiss/backend `docs/hardware-key-login.md`). Covered: the proof and the registration; every refusal before the agent
is asked (another API, account, user or purpose, no challenge, a foreign namespace, no key in the agent, no active PIV
key, no agent); a refusal of the API with its code; the owner's `key_check` (role token proven, one query, and the
refusal of a Debug role issued without a key).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import runpy
import shutil
import subprocess
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner.dfxdebug import hardware_key, key_check

API = "https://dfx-api.example.test/v1"
ADDRESS = "wallet-of-the-platform-account"
SIGNATURE = "first-factor-signature-of-the-platform-account"
CHALLENGE = "C" * 43
pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("ssh-agent", "ssh-add", "ssh-keygen")), reason="needs OpenSSH"
)


def jwt(**claims: Any) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part(claims)}.c2ln"


PENDING = jwt(role="Account", account=7, hardwareKeyUser=9, exp=4102444800)
PROVEN = jwt(role="Debug", account=7, user=9, hardwareKey=42, exp=4102444800)
UNPROVEN = jwt(role="Debug", account=7, user=9, exp=4102444800)


def message(purpose: str = "Login", api: str = API, account: str = "7", user: str = "9") -> str:
    return "\n".join(
        [
            f"DFX API hardware key {purpose}",
            f"api: {api}",
            f"account: {account}",
            f"user: {user}",
            f"challenge: {CHALLENGE}",
            "expiry: 2030-01-01T00:00:00.000Z",
        ]
    )


class Agent:
    """An ssh-agent on a socket of its own with software Ed25519 keys."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sock = str(root / "agent.sock")
        out = subprocess.run(["ssh-agent", "-a", self.sock, "-s"], check=True, capture_output=True, text=True).stdout
        self.pid = out.split("SSH_AGENT_PID=", 1)[1].split(";", 1)[0]

    def key(self, name: str, *, add: bool = True) -> str:
        path = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)], check=True)
        if add:
            env = {**os.environ, "SSH_AUTH_SOCK": self.sock}
            subprocess.run(["ssh-add", "-q", str(path)], check=True, capture_output=True, env=env)
        return " ".join(Path(f"{path}.pub").read_text().split()[:2])

    def stop(self) -> None:
        subprocess.run(["kill", self.pid], check=False)


@pytest.fixture
def agent(tmp_path: Path) -> Iterator[Agent]:
    found = Agent(tmp_path)
    yield found
    found.stop()


class Api:
    """The DFX API as far as the proof uses it; every request recorded as `METHOD path`."""

    def __init__(self, root: Path, registered: str) -> None:
        self.root = root
        self.registered = registered
        self.calls: list[str] = []
        self.sign_in = PENDING
        self.status: dict[str, Any] | None = {"nextStep": "Login", "paths": ["Piv"]}
        self.keys: list[dict[str, Any]] = [{"id": 42, "status": "Active", "path": "Piv", "publicKey": registered}]
        self.challenge: Any = None
        self.text = message()
        self.verified = PROVEN
        self.refuse: tuple[str, int, dict[str, Any]] | None = None

    def verify(self, text: str, signature: str, namespace: str) -> bool:
        (self.root / "allowed").write_text(f"platform {self.registered}\n")
        (self.root / "sig").write_text(signature)
        allowed, sig = str(self.root / "allowed"), str(self.root / "sig")
        done = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", allowed, "-I", "platform", "-n", namespace, "-s", sig],
            input=text,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode == 0

    def handle(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one answer per route of the double
        path = request.url.path.removeprefix("/v1/")
        self.calls.append(f"{request.method} {path}")
        body = json.loads(request.content or b"null")
        if self.refuse and self.refuse[0] == path:
            return httpx.Response(self.refuse[1], json=self.refuse[2])
        if path == "auth/signIn":
            return httpx.Response(201, json={"accessToken": self.sign_in})
        if path in ("auth/hardwareKey/challenge", "auth/hardwareKey/enrollment/challenge"):
            purpose = "Login" if path.endswith("hardwareKey/challenge") else "Enrollment"
            namespace = hardware_key.NAMESPACES[purpose]
            text = self.text if purpose == "Login" else self.text.replace("Login", "Enrollment", 1)
            return httpx.Response(
                201, json=self.challenge or {"challenge": CHALLENGE, "message": text, "namespace": namespace}
            )
        if path == "auth/hardwareKey/status":
            return (
                httpx.Response(200, content=b"not json")
                if self.status is None
                else httpx.Response(200, json=self.status)
            )
        if path == "auth/hardwareKey" and request.method == "GET":
            return httpx.Response(200, json=self.keys)
        if path == "auth/hardwareKey/verify":
            ok = body["challenge"] == CHALLENGE and self.verify(self.text, body["signature"], "login@api.dfx.swiss")
            return (
                httpx.Response(201, json={"accessToken": self.verified})
                if ok
                else httpx.Response(
                    401, json={"statusCode": 401, "code": "HardwareKeySignatureInvalid", "message": "bad signature"}
                )
            )
        if path == "auth/hardwareKey" and request.method == "POST":
            text = self.text.replace("Login", "Enrollment", 1)
            ok = body["publicKey"] == self.registered and self.verify(
                text, body["signature"], "enrollment@api.dfx.swiss"
            )
            return (
                httpx.Response(201, json={"id": 42, "status": "Active", "fingerprint": "SHA256:x", "serial": 1})
                if ok
                else (httpx.Response(400, json={"code": "HardwareKeyMismatch", "message": "not the same key"}))
            )
        if path == "support/debug":
            ok = request.headers.get("authorization") == f"Bearer {PROVEN}"
            return httpx.Response(201, json={"keys": ["n"], "rows": [[12]]}) if ok else httpx.Response(403, json={})
        return httpx.Response(404, json={"message": "Cannot " + request.method})


def run(api: Api, coro_of: Any) -> Any:
    async def main() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(api.handle)) as client:
            return await coro_of(client)

    return asyncio.run(main())


def test_the_key_in_the_agent_proves_the_role(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    agent.key("other")
    token = run(api, lambda c: hardware_key.prove(c, API + "/", PENDING, agent.sock))
    assert token == PROVEN
    assert api.calls == [
        "GET auth/hardwareKey/status",
        "GET auth/hardwareKey",
        "POST auth/hardwareKey/challenge",
        "POST auth/hardwareKey/verify",
    ]


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        (message(api="https://api.dfx.swiss/v1"), "Login message of https://dfx-api.example.test/v1"),
        (message(account="8"), "for this account and user"),
        (message(user="10"), "for this account and user"),
        (message(purpose="Enrollment"), "Login message"),
        (message().rsplit("\n", 1)[0], "Login message"),
        (message().replace("expiry:", "until:"), "with an expiry"),
    ],
)
def test_a_message_of_another_api_account_user_or_purpose_is_never_signed(
    agent: Agent, tmp_path: Path, text: str, needle: str
) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.text = text
    with pytest.raises(hardware_key.HardwareKeyError, match=needle):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    assert "POST auth/hardwareKey/verify" not in api.calls


@pytest.mark.parametrize(
    "challenge",
    [
        {"message": message(), "namespace": "login@api.dfx.swiss"},
        {"challenge": CHALLENGE, "message": message(), "namespace": "git"},
    ],
)
def test_no_challenge_or_a_foreign_namespace_is_never_signed(agent: Agent, tmp_path: Path, challenge: Any) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.challenge = challenge
    with pytest.raises(hardware_key.HardwareKeyError, match="nothing was signed"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    assert "POST auth/hardwareKey/verify" not in api.calls


def test_a_token_without_account_is_never_signed(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    with pytest.raises(hardware_key.HardwareKeyError, match="names no account or user"):
        run(api, lambda c: hardware_key.prove(c, API, jwt(role="Account", hardwareKeyUser=9), agent.sock))


def test_the_key_must_be_an_active_piv_key_held_by_the_agent(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.keys = [{**api.keys[0], "status": "Revoked"}, {"id": 43, "status": "Active", "path": "WebAuthn"}]
    with pytest.raises(hardware_key.HardwareKeyError, match="no active PIV key"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    other = Api(tmp_path, agent.key("registered-elsewhere", add=False))
    with pytest.raises(hardware_key.HardwareKeyError, match="is the YubiKey plugged in"):
        run(other, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    assert "POST auth/hardwareKey/challenge" not in api.calls + other.calls


def test_no_agent_and_no_registration_stop(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    with pytest.raises(hardware_key.HardwareKeyError, match="No ssh-agent socket"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, str(tmp_path / "missing.sock")))
    for step, needle in (("Register", "register the YubiKey"), ("Done", "instead of Login")):
        api.status = {"nextStep": step}
        with pytest.raises(hardware_key.HardwareKeyError, match=needle):
            run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))


def test_a_proven_role_token_renews_itself_without_a_new_first_factor(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.status = {"nextStep": "Done", "proven": True}
    renewed = jwt(role="Debug", account=7, user=9, hardwareKey=42, exp=4102444900)
    api.verified = renewed
    assert run(api, lambda c: hardware_key.prove(c, API, PROVEN, agent.sock)) == renewed
    assert "POST auth/signIn" not in api.calls
    assert "POST auth/hardwareKey/verify" in api.calls


def test_unusable_answers_of_the_api_stop(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.status = None  # a body that is no JSON
    with pytest.raises(hardware_key.HardwareKeyError, match="status None instead of Login"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    api.status = {"nextStep": "Login"}
    api.challenge = ["not", "an", "object"]
    with pytest.raises(hardware_key.HardwareKeyError, match="answered no challenge"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    api.challenge = None
    api.verified = ""
    with pytest.raises(hardware_key.HardwareKeyError, match="proof without a token"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))


def test_claims_of_a_malformed_token_are_empty() -> None:
    assert hardware_key.claims("only.two") == {}
    assert hardware_key.claims("a.!!!.c") == {}
    assert hardware_key.claims("a." + base64.urlsafe_b64encode(b"[1, 2]").decode().rstrip("=") + ".c") == {}
    assert hardware_key.claims(PENDING)["hardwareKeyUser"] == 9


def test_an_empty_or_silent_agent(agent: Agent, tmp_path: Path) -> None:
    assert hardware_key.agent_keys(agent.sock) == []  # "The agent has no identities." is no key
    not_an_agent = tmp_path / "plain-file.sock"
    not_an_agent.write_text("")
    with pytest.raises(hardware_key.HardwareKeyError, match="does not answer"):
        hardware_key.agent_keys(str(not_an_agent))


def test_an_agent_that_refuses_this_user_is_no_empty_agent(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
    # ssh-add -L of a user the agent does not serve (another uid): exit 1 with this text on stderr, nothing on stdout.
    refused = subprocess.CompletedProcess(
        ["ssh-add", "-L"], 1, "", "error fetching identities: communication with agent failed\n"
    )
    monkeypatch.setattr(hardware_key.subprocess, "run", lambda *a, **k: refused)
    with pytest.raises(hardware_key.HardwareKeyError, match=r"refuses this user .*communication with agent failed"):
        hardware_key.agent_keys(agent.sock)


def test_a_signature_the_agent_cannot_make_names_the_reload(agent: Agent) -> None:
    # The agent does not hold this key - the same answer as a PKCS#11 key whose YubiKey was unplugged.
    missing = agent.key("not-in-agent", add=False)
    with pytest.raises(hardware_key.HardwareKeyError, match="unplugged, or the agent must load the key again"):
        hardware_key.sign(message(), missing, "Login", agent.sock)


def test_a_refusal_of_the_api_names_its_code(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.registered = agent.key("trusted", add=False)  # the API trusts another key than the one that signs
    api.keys = [{"id": 42, "status": "Active", "path": "Piv", "publicKey": agent.key("held")}]
    with pytest.raises(hardware_key.HardwareKeyRefused) as refused:
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))
    assert (refused.value.step, refused.value.status, refused.value.code) == (
        "verify",
        401,
        "HardwareKeySignatureInvalid",
    )
    api.refuse = ("auth/hardwareKey/status", 403, {"code": "HardwareKeyNotRequired", "message": ["no", "role"]})
    with pytest.raises(hardware_key.HardwareKeyRefused, match=r"\[HardwareKeyNotRequired\] no; role"):
        run(api, lambda c: hardware_key.prove(c, API, PENDING, agent.sock))


def test_the_registration_signs_the_enrollment_challenge_with_the_key(agent: Agent, tmp_path: Path) -> None:
    public = agent.key("platform")
    api = Api(tmp_path, public)
    pem = "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n"
    attestation = hardware_key.Attestation(pem, pem)
    stored = run(
        api, lambda c: hardware_key.enroll(c, API, PENDING, agent.sock, attestation=attestation, public_key=public)
    )
    assert stored["status"] == "Active"
    assert api.calls == ["POST auth/hardwareKey/enrollment/challenge", "POST auth/hardwareKey"]
    unknown = "ssh-ed25519 AAAA"
    with pytest.raises(hardware_key.HardwareKeyError, match="does not hold the key"):
        run(
            api, lambda c: hardware_key.enroll(c, API, PENDING, agent.sock, attestation=attestation, public_key=unknown)
        )


def test_the_attestation_is_read_with_ykman() -> None:
    pem = "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n"
    seen: list[list[str]] = []

    def ykman(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, pem, "")

    assert hardware_key.read_attestation(ykman) == hardware_key.Attestation(pem, pem)
    assert seen == [
        ["ykman", "piv", "keys", "attest", "9a", "-"],
        ["ykman", "piv", "certificates", "export", "f9", "-"],
    ]

    def broken(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "no YubiKey detected")

    with pytest.raises(hardware_key.HardwareKeyError, match="no YubiKey detected"):
        hardware_key.read_attestation(broken)


def test_the_owner_check_proves_the_key_and_runs_one_query(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    args = key_check.parse(["check", "--api-url", API, "--address", ADDRESS, "--sock", agent.sock])
    lines = asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))
    assert lines == ["role=Debug hardwareKey=42 expires=2100-01-01 00:00:00 UTC", "debug query ok: asset count=12"]
    assert api.calls[0] == "POST auth/signIn"
    assert api.calls[-1] == "POST support/debug"
    assert not any(secret in "\n".join(lines) for secret in (SIGNATURE, ADDRESS, PENDING, PROVEN))


def test_the_owner_check_refuses_a_debug_role_issued_without_a_key(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    api.sign_in = UNPROVEN
    args = key_check.parse(["check", "--api-url", API, "--address", ADDRESS, "--sock", agent.sock])
    with pytest.raises(hardware_key.HardwareKeyError, match="backend prerequisite of ADR-1252"):
        asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))
    assert "POST support/debug" not in api.calls


def test_the_owner_enroll_registers_the_single_agent_key(
    agent: Agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api(tmp_path, agent.key("platform"))
    pem = "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n"
    monkeypatch.setattr(hardware_key, "read_attestation", lambda: hardware_key.Attestation(pem, pem))
    args = key_check.parse(["enroll", "--api-url", API, "--address", ADDRESS, "--sock", agent.sock])
    lines = asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))
    assert lines == ["registered key id=42 status=Active fingerprint=SHA256:x serial=1"]
    agent.key("second")
    with pytest.raises(hardware_key.HardwareKeyError, match="holds 2 keys"):
        asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))
    named = key_check.parse(
        [*["enroll", "--api-url", API, "--address", ADDRESS], "--sock", agent.sock, "--public-key", api.registered]
    )
    assert asyncio.run(key_check.run(named, SIGNATURE, httpx.MockTransport(api.handle)))[0].startswith("registered key")


def test_the_owner_commands_stop_on_a_refused_or_empty_sign_in(agent: Agent, tmp_path: Path) -> None:
    api = Api(tmp_path, agent.key("platform"))
    args = key_check.parse(["check", "--api-url", API, "--address", ADDRESS, "--sock", agent.sock])
    api.refuse = ("auth/signIn", 401, {"message": "Invalid signature"})
    with pytest.raises(hardware_key.HardwareKeyRefused, match="sign-in: HTTP 401 Invalid signature"):
        asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))
    api.refuse = None
    api.sign_in = ""
    with pytest.raises(hardware_key.HardwareKeyError, match="answered no token"):
        asyncio.run(key_check.run(args, SIGNATURE, httpx.MockTransport(api.handle)))


def test_the_owner_command_prints_its_lines_and_runs_as_a_module(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def lines(args: Any, signature: str, transport: Any = None) -> list[str]:
        assert signature == SIGNATURE
        return ["role=Debug hardwareKey=42 expires=x", "debug query ok: asset count=12"]

    monkeypatch.setattr(key_check, "run", lines)
    monkeypatch.setattr("sys.stdin", io.StringIO(SIGNATURE + "\n"))
    assert key_check.main(["check", "--api-url", API, "--address", ADDRESS, "--sock", "/tmp/x"]) == 0
    assert capsys.readouterr().out == "role=Debug hardwareKey=42 expires=x\ndebug query ok: asset count=12\n"
    monkeypatch.undo()
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr("sys.argv", ["key_check", "check", "--api-url", API, "--address", ADDRESS])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # the module is imported already; runpy runs it again
        with pytest.raises(SystemExit) as ended:
            runpy.run_module("agent_runner.dfxdebug.key_check", run_name="__main__")
    assert ended.value.code == 2


def test_the_owner_commands_refuse_bad_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert key_check.main(["check", "--api-url", API, "--address", ADDRESS, "--sock", "/tmp/x"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO(SIGNATURE + "\n"))
    assert key_check.main(["check", "--api-url", "http://insecure", "--address", ADDRESS, "--sock", "/tmp/x"]) == 1
    assert "https://" in capsys.readouterr().err
    with pytest.raises(hardware_key.HardwareKeyError, match="No ssh-agent socket"):
        asyncio.run(
            key_check.run(key_check.parse(["check", "--api-url", API, "--address", ADDRESS, "--sock", ""]), SIGNATURE)
        )
