"""The runner's profile of itself (05-runner.md section 5.6, ADR-465).

On macOS py-spy needs root to read another process, and the runner account has no root. The installation
(`profiling.install`, `agent-runner service install --profile platform`) gives it exactly one root command: the
root-owned wrapper `WRAPPER` through `sudo -n` (sudoers rule `RULE_PATH`). The wrapper itself finds the PID of the
runner's LaunchDaemon - the runner never names a process - accepts only the checked options below and runs the pinned
py-spy with `--nonblocking`, never with local variables; it writes the profile to its standard output.

`command(options)` is the `sudo` command line (`profiler.checked`: never `--locals`); `capture(options)` runs it and
returns the output, bounded by `profiler.MAX_OUTPUT_BYTES` and by the capture's duration plus the grace.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from agent_guest import profiler

SUDO = "/usr/bin/sudo"
LIBEXEC = "/usr/local/libexec/agent-runner-profile"
WRAPPER = f"{LIBEXEC}/profile-runner"
READ_CHUNK = 64 * 1024

Spawn = Callable[[Sequence[str]], Awaitable[Any]]


def command(options: profiler.Options, wrapper: str = WRAPPER) -> list[str]:
    """`sudo -n WRAPPER record SECONDS RATE [--flag ...]` or `sudo -n WRAPPER dump [--flag ...]`."""
    words = [SUDO, "-n", wrapper, options.mode]
    if options.mode == "record":
        words += [str(options.seconds), str(options.rate)]
    return profiler.checked([*words, *(f"--{name}" for name in options.flags)])


async def spawn(argv: Sequence[str]) -> Any:
    return await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )


async def _read(stream: Any) -> bytes:
    """Standard output up to its end; `too_large` past `profiler.MAX_OUTPUT_BYTES`."""
    data = bytearray()
    while chunk := await stream.read(READ_CHUNK):
        data += chunk
        if len(data) > profiler.MAX_OUTPUT_BYTES:
            raise profiler.ProfileError("too_large")
    return bytes(data)


async def capture(options: profiler.Options, *, run: Spawn = spawn, wrapper: str = WRAPPER) -> bytes:
    """Profile the runner (module docstring); `ProfileError` `failed`, `timeout` or `too_large`."""
    try:
        process = await run(command(options, wrapper))
    except OSError:
        raise profiler.ProfileError("failed") from None
    try:
        data = await asyncio.wait_for(_read(process.stdout), timeout=profiler.timeout_of(options))
        code = await process.wait()
    except TimeoutError:
        raise profiler.ProfileError("timeout") from None
    finally:
        if process.returncode is None:
            # sudo forwards the signal to the wrapper; one that cannot be sent (already gone) changes nothing
            with contextlib.suppress(ProcessLookupError, PermissionError):
                process.kill()
            await process.wait()
    if code != 0:
        raise profiler.ProfileError("failed")
    return data
