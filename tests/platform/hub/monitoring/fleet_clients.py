"""Clients of `GET /v1/platform/fleet` in processes of their own (`test_fleet_timing.py`, phases `concurrent` and
`mutation`): the same requests as the test client's - signed with a browser session key (`agent-request-v1`), the
hub's response signature verified, every request and answer checked against the contract inside the call by the same
hooks (`tests.platform.hub.conftest.check_contract_request` and `check_contract_response`) - sent over a real socket to
the hub's app, so a client's work never shares the hub process (and its interpreter lock), as a browser's never does.

`run` is the body of one client process (started with `multiprocessing`'s `spawn`); `Spec` is everything it needs,
picklable: no connection, no key object."""

from __future__ import annotations

import os
import secrets
import time
import traceback
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_core.signing import b64url_encode, request_text, sha256_hex
from tests.platform.hub.conftest import (
    Exchange,
    check_contract_request,
    check_contract_response,
    check_response_signature,
    contracts_registry,
    p256_raw_signature,
)

CLIENT_CPUS = "FLEET_CLIENT_CPUS"


@dataclass(frozen=True)
class Spec:
    """One client: where the hub listens, the host it signs for, its session key and the hub's signing key."""

    url: str
    """`http://127.0.0.1:<port>` of the hub's server."""
    host: str
    """The hub's public host, which the hub puts into the signed text (`agent_hub.auth.gate.verify_with`)."""
    route: str
    rounds: int
    key_id: str
    private_pem: bytes
    hub_key: bytes
    hub_key_id: str
    agent_time: str
    """The hub's fixed clock as `Agent-Time` (the test client's `RequestSigner` sends the same)."""


class Signer(httpx.Auth):
    """`RequestSigner` of the test client for a hub behind a socket: the text names the hub's public host."""

    requires_request_body = True
    requires_response_body = True

    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        key = serialization.load_pem_private_key(spec.private_pem, password=None)
        assert isinstance(key, ec.EllipticCurvePrivateKey)
        self.key = key
        self.hub_key = Ed25519PublicKey.from_public_bytes(spec.hub_key)

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        spec = self.spec
        nonce = b64url_encode(secrets.token_bytes(16))
        text = request_text(
            spec.key_id,
            request.method,
            spec.host,
            request.url.raw_path.decode("ascii"),
            spec.agent_time,
            nonce,
            sha256_hex(request.content),
        )
        request.headers["Agent-Key"] = spec.key_id
        request.headers["Agent-Time"] = spec.agent_time
        request.headers["Agent-Nonce"] = nonce
        request.headers["Agent-Signature"] = b64url_encode(p256_raw_signature(self.key, text))
        response = yield request
        check_response_signature(response, Exchange(spec.key_id, nonce, spec.agent_time, self.hub_key, spec.hub_key_id))


def run(spec: Spec, ready: Any, start: Any, results: Any) -> None:
    """One client process: load the hooks and the contracts, wait for `start`, send `spec.rounds` requests one after
    another, each checked in full in the call; put a `Report`."""
    try:
        # on a machine with cores to spare, the clients may run on cores of their own, apart from the hub and its
        # database, as browsers do (`FLEET_CLIENT_CPUS`, e.g. `4-11`); unset, they share the machine's cores
        cpus = os.environ.get(CLIENT_CPUS)
        if cpus:
            low, _, high = cpus.partition("-")
            os.sched_setaffinity(0, range(int(low), int(high or low) + 1))
        contracts_registry()  # loaded before the clock starts, as the in-process client has them loaded
        hooks: dict[str, list[Callable[..., Any]]] = {
            "request": [check_contract_request],
            "response": [check_contract_response],
        }
        with httpx.Client(base_url=spec.url, auth=Signer(spec), event_hooks=hooks, timeout=120) as client:
            ready.set()
            start.wait(120)
            seconds: list[float] = []
            cpu: list[float] = []
            for _ in range(spec.rounds):
                began, used = time.perf_counter(), time.process_time()
                response = client.get(spec.route)
                response.json()
                assert response.status_code == 200, response.text[:500]
                seconds.append(time.perf_counter() - began)
                cpu.append(time.process_time() - used)
        results.put(Report(seconds, cpu, sorted(os.sched_getaffinity(0)), None))
    except BaseException:  # reported by the test
        ready.set()
        results.put(Report([], [], sorted(os.sched_getaffinity(0)), traceback.format_exc()))


@dataclass(frozen=True)
class Report:
    """What one client process measured: each request's time at the client, the CPU time the process spent on it
    (signing, receiving, the contract check of request and answer, decoding), the CPUs it was allowed to run on, and
    its failure."""

    seconds: list[float]
    cpu: list[float]
    cpus: list[int]
    failure: str | None
