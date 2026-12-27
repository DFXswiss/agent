"""The owner's commands on the key host of ADR-1252 section 4: register the platform's YubiKey and prove that it works.

    python -m agent_runner.dfxdebug.key_check enroll --api-url https://api.dfx.swiss/v1 --address <wallet> [--sock S]
    python -m agent_runner.dfxdebug.key_check check  --api-url https://api.dfx.swiss/v1 --address <wallet> [--sock S]

The wallet signature of the platform's read-only account (its first factor) comes on standard input only, never as an
argument. `--sock` is the ssh-agent socket in front of the YubiKey (default `SSH_AUTH_SOCK`).

- `enroll` signs in, reads the slot 9a attestation with `ykman` and registers the key the agent holds (it must hold
  exactly one key, or name it with `--public-key`).
- `check` signs in, proves the role with the key (`hardware_key.prove`) and runs one allow-listed count query on the
  debug endpoint. It fails when the API issues the account's role without a hardware key: the owner's rule is that the
  platform reads production only with its key, so that answer means the backend prerequisite of ADR-1252 section 1 is
  not deployed.

The output names the role, the key id and the expiry of the token and the row count of the query; no token, signature
or address is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Any

import httpx

from agent_runner.dfxdebug import hardware_key
from agent_runner.httpshare import AsyncClient

QUERY = {
    "table": "asset",
    "select": [{"kind": "aggregate", "column": "id", "aggregate": "count", "as": "n"}],
    "limit": 1,
}
NO_PROOF = (
    "The API issued the role {role} without a hardware key: the backend prerequisite of ADR-1252 section 1 (the"
    " platform account needs its key) is not deployed; the platform must not read with this account yet."
)


async def sign_in(client: httpx.AsyncClient, api_url: str, address: str, signature: str) -> str:
    response = await client.post(f"{api_url}/auth/signIn", json={"address": address, "signature": signature})
    if not response.is_success:
        raise hardware_key.api_refused("sign-in", response)
    body = hardware_key.json_body(response)
    token = body.get("accessToken") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise hardware_key.HardwareKeyError("The sign-in answered no token.")
    return token


def _expiry(token: str) -> str:
    exp = hardware_key.claims(token).get("exp")
    return datetime.fromtimestamp(exp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(exp, int) else "unknown"


async def check(client: httpx.AsyncClient, api_url: str, address: str, signature: str, sock: str) -> list[str]:
    token = await sign_in(client, api_url, address, signature)
    if hardware_key.claims(token).get("hardwareKeyUser") is not None:
        token = await hardware_key.prove(client, api_url, token, sock)
    session = hardware_key.claims(token)
    if session.get("hardwareKey") is None:
        raise hardware_key.HardwareKeyError(NO_PROOF.format(role=session.get("role")))
    answer = await hardware_key.api_call(client, "POST", f"{api_url}/support/debug", token, "query", body=QUERY)
    rows = answer.get("rows") if isinstance(answer, dict) else None
    count = rows[0][0] if isinstance(rows, list) and rows and isinstance(rows[0], list) and rows[0] else "?"
    return [
        f"role={session.get('role')} hardwareKey={session.get('hardwareKey')} expires={_expiry(token)}",
        f"debug query ok: asset count={count}",
    ]


async def enroll(
    client: httpx.AsyncClient, api_url: str, address: str, signature: str, sock: str, *, public_key: str | None
) -> list[str]:
    held = await asyncio.to_thread(hardware_key.agent_keys, sock)
    if public_key is None:
        if len(held) != 1:
            raise hardware_key.HardwareKeyError(
                f"The ssh-agent at {sock} holds {len(held)} keys; name the YubiKey's key with --public-key."
            )
        public_key = held[0]
    token = await sign_in(client, api_url, address, signature)
    attestation = await asyncio.to_thread(hardware_key.read_attestation)
    stored = await hardware_key.enroll(client, api_url, token, sock, attestation=attestation, public_key=public_key)
    return [
        f"registered key id={stored.get('id')} status={stored.get('status')} fingerprint={stored.get('fingerprint')}"
        f" serial={stored.get('serial')}"
    ]


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m agent_runner.dfxdebug.key_check", description=__doc__.split("\n")[0]
    )
    parser.add_argument("command", choices=["enroll", "check"])
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--sock", default=os.environ.get("SSH_AUTH_SOCK", ""))
    parser.add_argument("--public-key", default=None, help="the 'ssh-ed25519 AAAA...' line of the slot 9a key")
    return parser.parse_args(argv)


async def run(args: argparse.Namespace, signature: str, transport: Any = None) -> list[str]:
    if not args.api_url.startswith("https://"):
        raise hardware_key.HardwareKeyError("--api-url must start with https://")
    if not args.sock:
        raise hardware_key.HardwareKeyError("No ssh-agent socket: set SSH_AUTH_SOCK or --sock.")
    api_url = args.api_url.rstrip("/")
    async with AsyncClient(timeout=30.0, follow_redirects=False, transport=transport) as client:
        if args.command == "check":
            return await check(client, api_url, args.address, signature, args.sock)
        return await enroll(client, api_url, args.address, signature, args.sock, public_key=args.public_key)


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    signature = sys.stdin.readline().strip()
    if not signature:
        print("key_check: the wallet signature is expected as one line on standard input", file=sys.stderr)
        return 2
    try:
        for line in asyncio.run(run(args, signature)):
            print(line)
    except (hardware_key.HardwareKeyError, hardware_key.HardwareKeyRefused) as failed:
        print(f"key_check: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
