"""The runner's profile of itself (05-runner.md section 5.6, ADR-465).

On macOS py-spy needs root to read another process, and the runner account has no root. The installation
(`profiling.install`, `agent-runner service install --profile platform`) gives it exactly one root command: the
root-owned wrapper `WRAPPER` through `sudo -n` (sudoers rule `RULE_PATH`). The wrapper itself finds the PID of the
runner's LaunchDaemon - the runner never names a process - accepts only the checked options below and runs the pinned
py-spy with `--nonblocking` (except with `--native`, which py-spy supports only blocking), never with local variables;
it writes the profile to its standard output.

`command(options)` is the `sudo` command line (`profiler.checked`: never `--locals`); `capture(options)` runs it and
returns the output, bounded by `profiler.MAX_OUTPUT_BYTES` and by the capture's duration plus the grace.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from agent_guest import profiler
from agent_runner import spawner

SUDO = "/usr/bin/sudo"
LIBEXEC = "/usr/local/libexec/agent-runner-profile"
WRAPPER = f"{LIBEXEC}/profile-runner"
READ_CHUNK = 64 * 1024
STOP_SECONDS = 10.0
"""How long `stop` waits after each signal for the wrapper to end."""

Spawn = Callable[[Sequence[str]], Awaitable[Any]]


def command(options: profiler.Options, wrapper: str = WRAPPER) -> list[str]:
    """`sudo -n WRAPPER record SECONDS RATE [--flag ...]` or `sudo -n WRAPPER dump [--flag ...]`."""
    words = [SUDO, "-n", wrapper, options.mode]
    if options.mode == "record":
        words += [str(options.seconds), str(options.rate)]
    return profiler.checked([*words, *(f"--{name}" for name in options.flags)])


async def spawn(argv: Sequence[str]) -> Any:
    """The wrapper through `agent_runner.spawner` (`posix_spawn`, never a `fork` of the runner it profiles)."""
    return await spawner.start(
        argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )


async def _read(stream: Any) -> bytes:
    """Standard output up to its end; `too_large` past `profiler.MAX_OUTPUT_BYTES`."""
    data = bytearray()
    while chunk := await stream.read(READ_CHUNK):
        data += chunk
        if len(data) > profiler.MAX_OUTPUT_BYTES:
            raise profiler.ProfileError("too_large")
    return bytes(data)


async def _output(process: Any) -> tuple[bytes, int]:
    data = await _read(process.stdout)
    return data, await process.wait()


async def _drain(process: Any) -> None:
    """Read and drop the rest of the output until the wrapper ends (a full pipe would keep its `cat` waiting)."""
    while await process.stdout.read(READ_CHUNK):
        pass
    await process.wait()


async def stop(process: Any) -> None:
    """End a wrapper the runner no longer waits for, without ever blocking the handler: SIGTERM to `sudo`, which
    forwards it to the root wrapper (the runner account cannot signal root's processes itself), then at most
    `STOP_SECONDS` of draining; if it still runs, SIGKILL to `sudo` and the handler goes on (the wrapper's py-spy ends
    with its own `--duration`)."""
    for send in (process.terminate, process.kill):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            send()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_drain(process), timeout=STOP_SECONDS)
            return


async def capture(options: profiler.Options, *, run: Spawn = spawn, wrapper: str = WRAPPER) -> bytes:
    """Profile the runner (module docstring); `ProfileError` `failed`, `timeout` or `too_large`. The wait is bounded
    in every case (`stop`), so the handler always returns and frees its capture lock."""
    try:
        process = await run(command(options, wrapper))
    except OSError:
        raise profiler.ProfileError("failed") from None
    try:
        data, code = await asyncio.wait_for(_output(process), timeout=profiler.timeout_of(options))
    except TimeoutError:
        raise profiler.ProfileError("timeout") from None
    finally:
        if process.returncode is None:
            await stop(process)
    if code != 0:
        raise profiler.ProfileError("failed")
    return data
