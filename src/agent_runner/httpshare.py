"""What the runner's HTTP clients share in its long-running process (HOT-63).

`httpx` builds a TLS context with the whole CA bundle for every transport it creates (`ssl.create_default_context`,
about 2 ms and 700 KiB each), also for a Unix socket that never speaks TLS, and the object cycles of a closed client
keep that native memory until a full garbage collection, which counts objects, not bytes. A process that makes a
client per call therefore grows by megabytes per second under load (HOT-63: 10 to 14 MB/s, 4 GB within minutes, and
every `fork` and the event loop slowed with it).

- `tls_context(trust_env=)`: the one TLS context of the process per trust setting, built once. With `trust_env` the
  certificate variables `SSL_CERT_FILE` and `SSL_CERT_DIR` count (as in httpx): a change of them builds a new one.
  Every client the runner makes per call passes it as `verify=`.
- `guest_transport(path)`: the one transport of a guest's control socket (`GuestClient`), shared by every client of
  that socket - no TLS context and no connection pool per call. It keeps no idle connection: each request opens the
  socket and closes it after the answer, as every client per call did before, so nothing is bound to one event loop
  and a restarted guest never meets a stale connection. A client's `aclose` leaves it open (it serves the others).
  At most `GUEST_TRANSPORTS` sockets are kept; the least recently used goes first (it holds no connection, a request
  still running on it ends normally). Its sockets get buffers of `GUEST_BUFFER_BYTES`: macOS gives a Unix socket
  8 KiB, so a repository sent into a VM filled the buffer every 8 KiB and went through the event loop each time
  (200 MiB into a guest: 0.15 s of CPU with 8 KiB, 0.02 s with 1 MiB; the runner of 2026-12-26 with 128 sessions
  spent about a sixth of its loop there). What a guest sends is cut by the buffer of the other end, which Lima
  owns.
"""

from __future__ import annotations

import os
import socket
import ssl
from collections import OrderedDict

import httpx

GUEST_TRANSPORTS = 256
GUEST_LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=0)
"""No bound on concurrent requests to one guest (as with a client per call), no idle connection."""
GUEST_BUFFER_BYTES = 1024 * 1024
"""The send and receive buffer of a guest socket: one piece of a streamed file (`bulkio.PIECE_BYTES`). The system
takes memory for what waits in it only."""
GUEST_SOCKET_OPTIONS = (
    (socket.SOL_SOCKET, socket.SO_SNDBUF, GUEST_BUFFER_BYTES),
    (socket.SOL_SOCKET, socket.SO_RCVBUF, GUEST_BUFFER_BYTES),
)

_contexts: dict[tuple[bool, str | None, str | None], ssl.SSLContext] = {}
_guests: OrderedDict[str, httpx.AsyncHTTPTransport] = OrderedDict()


def tls_context(*, trust_env: bool = True) -> ssl.SSLContext:
    """The process's TLS context for clients with this `trust_env` (module docstring)."""
    env = (os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR")) if trust_env else (None, None)
    key = (trust_env, *env)
    found = _contexts.get(key)
    if found is None:
        found = _contexts[key] = httpx.create_ssl_context(trust_env=trust_env)
    return found


class SharedTransport(httpx.AsyncBaseTransport):
    """A transport shared by many clients: the client's `aclose` (the base class's, which does nothing) leaves it."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.inner.handle_async_request(request)


def guest_transport(path: str) -> SharedTransport:
    """The shared transport of the guest control socket `path` (module docstring)."""
    found = _guests.pop(path, None)
    if found is None:
        found = httpx.AsyncHTTPTransport(
            uds=path,
            verify=tls_context(trust_env=False),
            trust_env=False,
            limits=GUEST_LIMITS,
            socket_options=GUEST_SOCKET_OPTIONS,
        )
    _guests[path] = found
    while len(_guests) > GUEST_TRANSPORTS:
        _guests.popitem(last=False)
    return SharedTransport(found)
