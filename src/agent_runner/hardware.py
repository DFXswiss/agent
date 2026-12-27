"""A name for this computer from its hardware: the proposal for the label of its device (`device.profile`).

- macOS: model and chip of `system_profiler SPHardwareDataType` (`Model Name`, `Chip` without the maker's word
  "Apple"), for example "Mac Studio M5 Ultra" or "MacBook Pro M4 Max"; a Mac without a `Chip` line (an Intel Mac) is
  named by its model alone.
- Linux: maker and model from the firmware tables (`/sys/class/dmi/id/sys_vendor`, `product_name`; the maker is left
  out when the model already starts with it), else the device-tree model (single-board computers); the placeholders
  firmware writes for an unset field ("To Be Filled By O.E.M.", "System Product Name", ...) count as unset.
- Otherwise, and when the above gives nothing, the host name (its first label, never `localhost`).

The proposal is a single line of at most `NAME_MAX` code points (the label limit of `body_device_profile`) without
control characters, or None. The runner announces it on its live channel (`agent_runner.sync.ws`, header
`Agent-Device-Name`); an admin's client writes it as the device's label once while the device has none, and the web
shows it while no label is known. A label a person set always wins.

Beside it the runner announces the device's own name, the first label of its host name (`this_host_name`, header
`Agent-Host-Name`, ADR-3033), on every connection, whatever the hardware name is. It is a display name only: the hub
keeps it for a platform device, an admin's client writes it into the label, and nothing chooses or places by it.
"""

from __future__ import annotations

import re
import socket
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_runner import spawner

NAME_MAX = 100
PROFILER = ("/usr/sbin/system_profiler", "SPHardwareDataType")
PROFILER_TIMEOUT_S = 20.0
DMI = Path("/sys/class/dmi/id")
DEVICE_TREE_MODEL = Path("/proc/device-tree/model")
READ_MAX = 4096
MAKER_WORD = "Apple"
PLACEHOLDERS = frozenset(
    {
        "",
        "-",
        "0",
        "default string",
        "invalid",
        "n/a",
        "na",
        "none",
        "not applicable",
        "not available",
        "not specified",
        "null",
        "o.e.m.",
        "oem",
        "system manufacturer",
        "system product name",
        "system version",
        "to be filled by o.e.m.",
        "type1productconfigid",
        "unknown",
        "x.x",
    }
)
LOCAL_HOSTS = frozenset({"localhost", "localhost.localdomain"})
_SPACE_RE = re.compile(r"\s+")

Run = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
Read = Callable[[Path], "str | None"]


def clean(text: str | None) -> str | None:
    """`text` as a proposal: control and format characters dropped, white space collapsed, cut to `NAME_MAX` code
    points (at a word boundary when there is one); None when nothing is left."""
    if text is None:
        return None
    kept = "".join(
        " " if char.isspace() else char
        for char in text
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    single = _SPACE_RE.sub(" ", kept).strip()
    if len(single) > NAME_MAX:
        cut = single[: NAME_MAX + 1]
        head, _, _ = cut.rpartition(" ")
        single = (head if head else cut[:NAME_MAX]).strip()
    return single or None


def _useful(text: str | None) -> str | None:
    value = clean(text)
    return None if value is None or value.lower() in PLACEHOLDERS else value


def profiler_fields(output: str) -> dict[str, str]:
    """The `Key: Value` lines of the profiler's text output (the first occurrence of a key wins)."""
    found: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() and value.strip():
            found.setdefault(key.strip(), value.strip())
    return found


def mac_name(output: str) -> str | None:
    """Model and chip of a Mac from `system_profiler SPHardwareDataType` (module docstring)."""
    fields = profiler_fields(output)
    model = _useful(fields.get("Model Name"))
    if model is None:
        return None
    words = (_useful(fields.get("Chip")) or "").split(" ")
    chip = _useful(" ".join(words[1:] if words[0] == MAKER_WORD else words))
    return clean(model if chip is None else f"{model} {chip}")


def linux_name(read: Read) -> str | None:
    """Maker and model of a Linux computer from its firmware tables, else its device-tree model (module docstring)."""
    vendor = _useful(read(DMI / "sys_vendor"))
    product = _useful(read(DMI / "product_name"))
    if product is not None:
        if vendor is None or product.lower().startswith(vendor.lower()):
            return product
        return clean(f"{vendor} {product}")
    return _useful(read(DEVICE_TREE_MODEL))


def host_name(hostname: Callable[[], str]) -> str | None:
    """The first label of the host name; None for an empty one or `localhost` (also as the first label of a longer
    name, which names no computer)."""
    try:
        full = hostname()
    except OSError:
        return None
    if full.strip().lower() in LOCAL_HOSTS:
        return None
    label = clean(full.strip().split(".", 1)[0])
    return None if label is None or label.lower() in LOCAL_HOSTS else label


def this_host_name(hostname: Callable[[], str] = socket.gethostname) -> str | None:
    """The device's own name for the header `Agent-Host-Name` (module docstring): `host_name` of this computer."""
    return host_name(hostname)


def read_text(path: Path) -> str | None:
    """The beginning of a small system file (NUL bytes as spaces), None when it cannot be read."""
    try:
        with path.open("rb") as handle:
            data = handle.read(READ_MAX)
    except OSError:
        return None
    return data.replace(b"\x00", b" ").decode("utf-8", errors="replace")


def run_profiler(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run the profiler (list form, never a shell) through `agent_runner.spawner` (`posix_spawn`: the live channel's
    daemon asks for it); a missing or hanging program is an empty failure."""
    try:
        return spawner.run(list(argv), capture_output=True, text=True, check=False, timeout=PROFILER_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(list(argv), 1, "", "")


def suggestion(
    *,
    platform: str = sys.platform,
    run: Run = run_profiler,
    read: Read = read_text,
    hostname: Callable[[], str] = socket.gethostname,
) -> str | None:
    """The proposal for this computer (module docstring)."""
    name: str | None = None
    if platform == "darwin":
        done = run(PROFILER)
        name = mac_name(done.stdout) if done.returncode == 0 else None
    elif platform.startswith("linux"):
        name = linux_name(read)
    return name if name is not None else host_name(hostname)
