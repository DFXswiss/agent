"""The PIV hardware-key proof of the platform's own read-only DFX account (ADR-1252).

The owner decided that the platform reads production only with its own real YubiKey (2026-12-14). The DFX API proves a
hardware key on its PIV path (DFXswiss/backend `docs/hardware-key-login.md`, "Login (every client)" and "Registration"):
the key in PIV slot 9a signs a single-use challenge through ssh-agent, in the SSHSIG namespace of the purpose. This
module is that client, for the central executor (ADR-538 section 4, P4) and for the owner's check on the key host
(`python -m agent_runner.dfxdebug.key_check`, ADR-1252 section 4):

- `prove(client, api_url, token, sock)`: the pending account token of the sign-in, or a role token proven earlier (the
  renewal, which needs no new first factor), -> a new role token proven by the key.
- `enroll(client, api_url, token, sock, attestation)`: registers the slot 9a key for the account of the session.

The key never leaves the YubiKey: this module only asks the ssh-agent at `sock` (the host's narrow socket in front of
the YubiKey) to sign, with `ssh-keygen -Y sign`. It signs only a message of the six-line form of the API whose first
line names the expected purpose, whose `api:` line is exactly `api_url` and whose `account:` and `user:` lines are the
account and the user of the session's own token; anything else is refused before the agent is asked (a wrong API URL
must not relay a challenge of another API, docs/hardware-key-login.md, threat "Signature from another environment").
No token, signature or address is logged or returned in an error; a refusal of the API is `HardwareKeyRefused` with the
API's status, code and message.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from agent_runner.dfxdebug.client import TIMEOUT_SECONDS

LOGIN = "Login"
ENROLLMENT = "Enrollment"
NAMESPACES = {LOGIN: "login@api.dfx.swiss", ENROLLMENT: "enrollment@api.dfx.swiss"}
PATH = "Piv"


class HardwareKeyError(Exception):
    """The proof cannot be made on this side (no key in the agent, a message that is not signed, no agent)."""


class HardwareKeyRefused(Exception):
    """The API refused a step: its HTTP status, its `code` and its message, never the request."""

    def __init__(self, step: str, status: int, code: str | None, message: str | None) -> None:
        super().__init__(f"{step}: HTTP {status}" + (f" [{code}]" if code else "") + (f" {message}" if message else ""))
        self.step = step
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Attestation:
    """What `ykman` reads from the YubiKey for a registration: the slot 9a and f9 certificates (PEM)."""

    attestation: str
    intermediate: str


def claims(token: str) -> dict[str, Any]:
    """The payload of a JWT, read without checking its signature (it only names the session's account and user, which
    the message must repeat; the API checks the token itself)."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, binascii.Error, UnicodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def check_message(message: str, purpose: str, api_url: str, account: object, user: object) -> None:
    """Raise `HardwareKeyError` unless `message` is the API's text for `purpose`, this API, account and user."""
    lines = message.split("\n")
    expected = [
        f"DFX API hardware key {purpose}",
        f"api: {api_url.rstrip('/')}",
        f"account: {account}",
        f"user: {user}",
    ]
    if account is None or user is None:
        raise HardwareKeyError("The session token names no account or user; nothing was signed.")
    if len(lines) != 6 or lines[:4] != expected or not lines[4].startswith("challenge: "):
        raise HardwareKeyError(
            f"The challenge is not a {purpose} message of {api_url.rstrip('/')} for this account and user; nothing was"
            " signed."
        )
    if not lines[5].startswith("expiry: "):
        raise HardwareKeyError(f"The challenge is not a {purpose} message with an expiry; nothing was signed.")


def agent_keys(sock: str) -> list[str]:
    """The `type base64` lines of the keys the ssh-agent at `sock` holds (empty when it holds none)."""
    if not os.path.exists(sock):
        raise HardwareKeyError(f"No ssh-agent socket at {sock}: the YubiKey agent of the host is not running.")
    found = subprocess.run(
        ["ssh-add", "-L"],
        env={**os.environ, "SSH_AUTH_SOCK": sock},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    if found.returncode == 2:
        raise HardwareKeyError(f"The ssh-agent at {sock} does not answer.")
    if found.returncode == 1 and "The agent has no identities." in found.stdout:
        return []
    if found.returncode != 0:  # e.g. "communication with agent failed": the agent serves only its own uid
        raise HardwareKeyError(
            f"The ssh-agent at {sock} refuses this user or does not answer (it serves only its own uid):"
            f" {found.stderr.strip() or found.stdout.strip()}"
        )
    return [" ".join(line.split()[:2]) for line in found.stdout.splitlines() if len(line.split()) >= 2]


def sign(message: str, public_key: str, purpose: str, sock: str) -> str:
    """The armored SSH signature of `message` by the agent's key `public_key` in the namespace of `purpose`."""
    with tempfile.TemporaryDirectory(prefix="dfx-hk-") as directory:
        path = os.path.join(directory, "key.pub")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(public_key + "\n")
        signed = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", path, "-n", NAMESPACES[purpose]],
            input=message,
            env={**os.environ, "SSH_AUTH_SOCK": sock},
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    if signed.returncode != 0 or not signed.stdout.startswith("-----BEGIN SSH SIGNATURE-----"):
        reason = " ".join(line for line in signed.stderr.splitlines() if not line.startswith("Signing data"))
        # A key loaded over PKCS#11 stays listed after the YubiKey is unplugged; only the signature fails then, and the
        # agent needs `ssh-add -e` and `-s` of the provider again (ADR-1252 section 2).
        raise HardwareKeyError(
            "The YubiKey did not sign (unplugged, or the agent must load the key again)"
            + (f": {reason.strip()}" if reason.strip() else ".")
        )
    return signed.stdout


def json_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def api_refused(step: str, response: httpx.Response) -> HardwareKeyRefused:
    body = json_body(response)
    body = body if isinstance(body, dict) else {}
    message = body.get("message")
    if isinstance(message, list):
        message = "; ".join(str(item) for item in message)
    code = body.get("code")
    return HardwareKeyRefused(
        step,
        response.status_code,
        code if isinstance(code, str) else None,
        message if isinstance(message, str) else None,
    )


async def api_call(client: httpx.AsyncClient, method: str, url: str, token: str, step: str, *, body: Any = None) -> Any:
    response = await client.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"})
    if not response.is_success:
        raise api_refused(step, response)
    return json_body(response)


async def _registered_key_in_agent(client: httpx.AsyncClient, api_url: str, token: str, sock: str) -> str:
    keys = await api_call(client, "GET", f"{api_url}/auth/hardwareKey", token, "keys")
    active = {
        " ".join(str(key.get("publicKey", "")).split()[:2])
        for key in (keys if isinstance(keys, list) else [])
        if isinstance(key, dict) and key.get("status") == "Active" and key.get("path") == PATH
    }
    if not active:
        raise HardwareKeyError("The account has no active PIV key; register the YubiKey's slot 9a key first.")
    held = await asyncio.to_thread(agent_keys, sock)
    for key in held:
        if key in active:
            return key
    raise HardwareKeyError(
        f"The ssh-agent at {sock} holds no active PIV key of the account: is the YubiKey plugged in?"
    )


async def _signed(
    purpose: str, challenge: Any, *, api_url: str, token: str, public_key: str, sock: str
) -> dict[str, str]:
    if not isinstance(challenge, dict):
        raise HardwareKeyError("The API answered no challenge; nothing was signed.")
    value, message, namespace = challenge.get("challenge"), challenge.get("message"), challenge.get("namespace")
    if not isinstance(value, str) or not isinstance(message, str) or namespace != NAMESPACES[purpose]:
        raise HardwareKeyError(f"The API answered no {purpose} challenge in {NAMESPACES[purpose]}; nothing was signed.")
    session = claims(token)
    check_message(
        message, purpose, api_url, session.get("account"), session.get("hardwareKeyUser", session.get("user"))
    )
    signature = await asyncio.to_thread(sign, message, public_key, purpose, sock)
    return {"challenge": value, "signature": signature}


async def prove(client: httpx.AsyncClient, api_url: str, token: str, sock: str) -> str:
    """A role token proven by the account's YubiKey, from the session `token`: the pending account token, or a role
    token proven earlier (the API answers `Done` for it and takes it as the session of a new proof, `getTargetUser`)."""
    api_url = api_url.rstrip("/")
    status = await api_call(client, "GET", f"{api_url}/auth/hardwareKey/status", token, "status")
    step = status.get("nextStep") if isinstance(status, dict) else None
    renewal = step == "Done" and claims(token).get("hardwareKey") is not None
    if step == "Register":
        raise HardwareKeyError("The account has no active hardware key; register the YubiKey's slot 9a key first.")
    if step != "Login" and not renewal:
        raise HardwareKeyError(f"The API answered the hardware-key status {step!r} instead of Login.")
    public_key = await _registered_key_in_agent(client, api_url, token, sock)
    challenge = await api_call(client, "POST", f"{api_url}/auth/hardwareKey/challenge", token, "challenge")
    answer = await _signed(LOGIN, challenge, api_url=api_url, token=token, public_key=public_key, sock=sock)
    proven = await api_call(client, "POST", f"{api_url}/auth/hardwareKey/verify", token, "verify", body=answer)
    role_token = proven.get("accessToken") if isinstance(proven, dict) else None
    if not isinstance(role_token, str) or not role_token:
        raise HardwareKeyError("The API answered the proof without a token.")
    return role_token


async def enroll(
    client: httpx.AsyncClient, api_url: str, token: str, sock: str, *, attestation: Attestation, public_key: str
) -> dict[str, Any]:
    """Register the agent's key `public_key` (the YubiKey's slot 9a key) for the account of `token`; the stored key."""
    api_url = api_url.rstrip("/")
    if public_key not in await asyncio.to_thread(agent_keys, sock):
        raise HardwareKeyError(f"The ssh-agent at {sock} does not hold the key to register.")
    challenge = await api_call(client, "POST", f"{api_url}/auth/hardwareKey/enrollment/challenge", token, "enrollment")
    answer = await _signed(ENROLLMENT, challenge, api_url=api_url, token=token, public_key=public_key, sock=sock)
    body = {
        **answer,
        "publicKey": public_key,
        "attestation": attestation.attestation,
        "attestationIntermediate": attestation.intermediate,
    }
    stored = await api_call(client, "POST", f"{api_url}/auth/hardwareKey", token, "register", body=body)
    return stored if isinstance(stored, dict) else {}


def read_attestation(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> Attestation:
    """Slot 9a's attestation and the f9 certificate, read with `ykman` from the plugged-in YubiKey."""
    texts = []
    for args in (["ykman", "piv", "keys", "attest", "9a", "-"], ["ykman", "piv", "certificates", "export", "f9", "-"]):
        done = run(args, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
        if done.returncode != 0 or "BEGIN CERTIFICATE" not in done.stdout:
            raise HardwareKeyError(f"{' '.join(args[:4])} failed: {done.stderr.strip() or 'no certificate'}")
        texts.append(done.stdout)
    return Attestation(texts[0], texts[1])
