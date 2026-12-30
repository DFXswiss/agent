"""Installs the macOS menu bar app of agent.dfx.swiss (native/macos-menu-bar, ADR-4509) on this Mac.

- `python3 scripts/menu_bar_app.py install` (`make menu-bar-app`): builds the app with Apple's Command Line Tools in a
  temporary folder, makes `DFX Agent Menu.app` of it, signs it ad hoc, puts it into `~/Applications` and opens it.
  A repeated install replaces the former one.
- `python3 scripts/menu_bar_app.py uninstall` (`make menu-bar-app-uninstall`): ends the app and removes it together with
  its settings.

Neither touches an app of another maker at that path. Standard library only, and it runs with the Python 3.9 of the
Command Line Tools: a Mac that only installs the app needs nothing else.
"""

from __future__ import annotations

import argparse
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers.expat import ExpatError

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "native" / "macos-menu-bar"
RESOURCES = (PACKAGE / "texts.json", ROOT / "contracts" / "subscriptions" / "kinds.json")
"""The files the app reads at run time: its texts and the registry of the subscription kinds."""
NAME = "DFX Agent Menu"
APP = f"{NAME}.app"
IDENTIFIER = "swiss.dfx.agent.menu"
PROGRAM = "DFXAgentMenu"
MINIMUM = 15
"""The oldest macOS the app runs on (`platforms` of Package.swift)."""
INFO = {
    "CFBundleDevelopmentRegion": "en",
    "CFBundleDisplayName": NAME,
    "CFBundleExecutable": PROGRAM,
    "CFBundleIdentifier": IDENTIFIER,
    "CFBundleInfoDictionaryVersion": "6.0",
    "CFBundleLocalizations": ["en", "de"],
    "CFBundleName": NAME,
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "1.0",
    "CFBundleVersion": "1",
    "LSMinimumSystemVersion": f"{MINIMUM}.0",
    "LSUIElement": True,
    "NSHighResolutionCapable": True,
}
SWIFT = "/usr/bin/swift"
XCODE_SELECT = "/usr/bin/xcode-select"
CODESIGN = "/usr/bin/codesign"
OPEN = "/usr/bin/open"
PKILL = "/usr/bin/pkill"
DEFAULTS = "/usr/bin/defaults"


class InstallError(Exception):
    """Why nothing was installed or removed, in words for the person."""


@dataclass
class Local:
    """This computer as the commands see it; tests replace its programs and its home."""

    home: Path = field(default_factory=Path.home)
    system: str = sys.platform
    version: str = field(default_factory=lambda: platform.mac_ver()[0])
    execute: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    say: Callable[[str], object] = print

    @property
    def app(self) -> Path:
        return self.home / "Applications" / APP

    def run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return self.execute(list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)


def require_mac(local: Local) -> None:
    if local.system != "darwin":
        raise InstallError(f"{NAME} runs on macOS only.")


def require_tools(local: Local) -> None:
    """macOS 15 or later and the Command Line Tools (or an Xcode, which holds them)."""
    major = local.version.split(".")[0]
    if not major.isdigit() or int(major) < MINIMUM:
        raise InstallError(f"{NAME} needs macOS {MINIMUM} or later; this Mac runs {local.version or 'an unknown one'}.")
    if local.run(XCODE_SELECT, "-p").returncode != 0:
        raise InstallError("Apple's Command Line Tools are missing. Install them with: xcode-select --install")


def present(app: Path) -> bool:
    """Whether the app is installed; an `InstallError` when something else lies at its path."""
    try:
        os.lstat(app)
    except FileNotFoundError:
        return False
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except (OSError, ValueError, ExpatError):
        info = None
    if app.is_symlink() or not isinstance(info, dict) or info.get("CFBundleIdentifier") != IDENTIFIER:
        raise InstallError(f"{app} is not this app, so it stays as it is. Move it away and try again.")
    return True


def error_lines(output: str) -> list[str]:
    """The lines of a build that name an error, each once and without colour codes. The compiler repeats an error in a
    drawing of the source, whose lines begin with `|`; those are left out."""
    lines = [line.strip() for line in re.sub(r"\x1b\[[0-9;]*m", "", output).splitlines()]
    return list(dict.fromkeys(line for line in lines if "error:" in line and not line.startswith("|")))


def build(local: Local, folder: Path) -> Path:
    """The signed bundle, built in `folder`."""
    scratch = folder / "build"
    command = (SWIFT, "build", "--configuration", "release", "--product", PROGRAM, "--package-path", str(PACKAGE))
    done = local.run(*command, "--scratch-path", str(scratch))
    if done.returncode != 0:
        raise InstallError(
            "\n".join([*error_lines(done.stdout), f"The build failed. The full output: {shlex.join(command)}"])
        )
    contents = folder / APP / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    shutil.copy2(scratch / "release" / PROGRAM, contents / "MacOS" / PROGRAM)
    for file in RESOURCES:
        shutil.copyfile(file, contents / "Resources" / file.name)
    (contents / "Info.plist").write_bytes(plistlib.dumps(INFO))
    signed = local.run(CODESIGN, "--force", "--sign", "-", str(folder / APP))
    if signed.returncode != 0:
        raise InstallError(f"{signed.stdout}\nmacOS could not sign the app (codesign, above).")
    return folder / APP


def end(local: Local) -> None:
    """Ends the running app of this account; it is no error when none runs."""
    local.run(PKILL, "-U", str(os.getuid()), "-x", PROGRAM)


def install(local: Local) -> None:
    require_mac(local)
    require_tools(local)
    present(local.app)  # refuse before the build, which takes minutes
    local.say(f"Building {NAME} ...")
    with tempfile.TemporaryDirectory(prefix="dfx-agent-menu-") as folder:
        built = build(local, Path(folder))
        local.app.parent.mkdir(parents=True, exist_ok=True)
        if present(local.app):
            end(local)
            shutil.rmtree(local.app)
        shutil.move(str(built), str(local.app))
    local.say(f"Installed {local.app}.")
    if local.run(OPEN, str(local.app)).returncode != 0:
        local.say("It did not open by itself: open it in the Finder.")


def uninstall(local: Local) -> None:
    require_mac(local)
    if not present(local.app):
        local.say(f"{NAME} is not installed.")
        return
    end(local)
    shutil.rmtree(local.app)
    local.run(DEFAULTS, "delete", IDENTIFIER)
    local.say(f"Removed {local.app} and its settings.")


def main(argv: Sequence[str] | None = None, local: Local | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Install or remove {NAME} on this Mac.")
    commands = {"install": install, "uninstall": uninstall}
    parser.add_argument("command", choices=sorted(commands))
    chosen = commands[parser.parse_args(argv).command]
    try:
        chosen(local or Local())
    except (InstallError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
