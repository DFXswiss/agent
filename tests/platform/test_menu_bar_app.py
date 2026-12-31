"""The macOS menu bar app (native/macos-menu-bar, ADR-4509): its install script, and its texts against the web client's.

The script runs with a double of the Mac: no test builds, signs, opens or ends anything, or touches the real home.
The Swift part has its own tests (`swift test`), which no CI job runs.
"""

from __future__ import annotations

import importlib.util
import json
import plistlib
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "menu_bar_app.py"
PACKAGE = REPO_ROOT / "native" / "macos-menu-bar"
CATALOGS = REPO_ROOT / "web" / "src" / "core" / "i18n"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("menu_bar_app", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["menu_bar_app"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _script()


@dataclass
class Mac:
    """A Mac whose programs only answer; `swift build` leaves a program in its scratch folder like the real one.
    `failing` names the programs that fail."""

    home: Path
    system: str = "darwin"
    version: str = "15.6.1"
    failing: set[str] = field(default_factory=set)
    output: str = "what the program said"
    calls: list[list[str]] = field(default_factory=list)
    said: list[str] = field(default_factory=list)

    def execute(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        assert options["check"] is False
        self.calls.append(argv)
        if argv[0] in self.failing:
            return subprocess.CompletedProcess(argv, 1, self.output, None)
        if argv[0] == TOOL.SWIFT:
            release = Path(argv[argv.index("--scratch-path") + 1]) / "release"
            release.mkdir(parents=True)
            (release / TOOL.PROGRAM).write_bytes(b"program")
        return subprocess.CompletedProcess(argv, 0, "", None)

    def run(self, command: str) -> int:
        local = TOOL.Local(self.home, self.system, self.version, self.execute, self.said.append)
        return int(TOOL.main([command], local))

    @property
    def app(self) -> Path:
        return self.home / "Applications" / "DFX Agent.app"

    @property
    def former(self) -> Path:
        return self.home / "Applications" / "DFX Agent Menu.app"

    @property
    def programs(self) -> list[str]:
        return [call[0] for call in self.calls]


@pytest.fixture
def mac(tmp_path: Path) -> Mac:
    return Mac(tmp_path / "home")


def test_install_builds_signs_places_and_opens_the_app(mac: Mac) -> None:
    assert mac.run("install") == 0
    contents = mac.app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert (info["CFBundleIdentifier"], info["CFBundleName"]) == ("swiss.dfx.agent.menu", "DFX Agent")
    assert info["CFBundleDisplayName"] == "DFX Agent"
    assert (info["LSUIElement"], info["LSMinimumSystemVersion"]) == (True, "15.0")
    assert info["CFBundleLocalizations"] == ["en", "de"]
    assert (contents / "MacOS" / info["CFBundleExecutable"]).read_bytes() == b"program"
    for source in (PACKAGE / "texts.json", REPO_ROOT / "contracts" / "subscriptions" / "kinds.json"):
        assert (contents / "Resources" / source.name).read_bytes() == source.read_bytes()
    assert mac.programs == [TOOL.XCODE_SELECT, TOOL.SWIFT, TOOL.CODESIGN, TOOL.OPEN]
    build, sign = mac.calls[1], mac.calls[2]
    assert build[build.index("--package-path") + 1] == str(PACKAGE)
    assert sign[1:4] == ["--force", "--sign", "-"]  # ad hoc: no identity, no certificate
    assert mac.said[-1] == f"Installed {mac.app}."


def test_a_repeated_install_ends_and_replaces_the_former_app(mac: Mac) -> None:
    mac.run("install")
    (mac.app / "Contents" / "old").write_text("old", encoding="utf-8")
    mac.calls.clear()
    assert mac.run("install") == 0
    assert not (mac.app / "Contents" / "old").exists()
    assert mac.programs == [TOOL.XCODE_SELECT, TOOL.SWIFT, TOOL.CODESIGN, TOOL.PKILL, TOOL.OPEN]
    assert mac.calls[3][-2:] == ["-x", TOOL.PROGRAM]


def test_an_app_that_does_not_open_stays_installed(mac: Mac) -> None:
    mac.failing = {TOOL.OPEN}
    assert mac.run("install") == 0
    assert mac.app.is_dir()
    assert "open it in the Finder" in mac.said[-1]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"system": "linux"}, "runs on macOS only"),
        ({"version": "14.7"}, "needs macOS 15 or later; this Mac runs 14.7"),
        ({"version": ""}, "needs macOS 15 or later; this Mac runs an unknown one"),
        ({"failing": {"/usr/bin/xcode-select"}}, "xcode-select --install"),
        ({"failing": {"/usr/bin/swift"}}, "The build failed. The full output: /usr/bin/swift build"),
        ({"failing": {"/usr/bin/codesign"}}, "what the program said\nmacOS could not sign the app"),
    ],
)
def test_each_error_of_an_install_is_named_and_installs_nothing(
    mac: Mac, capsys: pytest.CaptureFixture[str], change: dict[str, Any], message: str
) -> None:
    for name, value in change.items():
        setattr(mac, name, value)
    assert mac.run("install") == 1
    assert message in capsys.readouterr().err
    assert not mac.app.exists()
    assert TOOL.OPEN not in mac.programs


def test_a_failed_build_shows_each_error_once_and_no_guessed_cause(
    mac: Mac, capsys: pytest.CaptureFixture[str]
) -> None:
    error = "/a/Glass.swift:146:6: \x1b[31merror: \x1b[0mno plugin"
    mac.failing = {TOOL.SWIFT}
    mac.output = f"swiftc -a -b\n{error}\n  |      `- error: no plugin\n{error}\n/a/B.swift:1:1: warning: old\n"
    assert mac.run("install") == 1
    assert capsys.readouterr().err.splitlines() == [
        "/a/Glass.swift:146:6: error: no plugin",
        "The build failed. The full output: /usr/bin/swift build --configuration release --product DFXAgentMenu"
        f" --package-path {shlex.quote(str(PACKAGE))}",
    ]


def test_a_failed_build_keeps_the_former_app(mac: Mac) -> None:
    mac.run("install")
    mac.failing = {TOOL.SWIFT}
    assert mac.run("install") == 1
    assert (mac.app / "Contents" / "MacOS" / TOOL.PROGRAM).is_file()
    assert TOOL.PKILL not in mac.programs


def test_a_copy_that_fails_keeps_the_former_app(
    mac: Mac, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    mac.run("install")
    mac.calls.clear()

    def full(*_paths: str) -> str:
        raise OSError("no space left")

    monkeypatch.setattr(TOOL.shutil, "move", full)
    assert mac.run("install") == 1
    assert "no space left" in capsys.readouterr().err
    assert (mac.app / "Contents" / "MacOS" / TOOL.PROGRAM).is_file()
    assert list(mac.app.parent.iterdir()) == [mac.app]
    assert TOOL.PKILL not in mac.programs


def _link(app: Path) -> None:
    app.parent.joinpath("other").mkdir()
    app.symlink_to("other")


def _file(app: Path) -> None:
    app.write_text("a file", encoding="utf-8")


def _bundle(info: bytes) -> Callable[[Path], None]:
    def make(app: Path) -> None:
        (app / "Contents").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(info)

    return make


@pytest.mark.parametrize("command", ["install", "uninstall"])
@pytest.mark.parametrize(
    "foreign",
    [
        _link,
        _file,
        _bundle(plistlib.dumps({"CFBundleIdentifier": "example.other"})),
        _bundle(plistlib.dumps(["no dictionary"])),
        _bundle(b"no plist"),
        _bundle(b"<?xml version='1.0'?><plist><dict>"),
    ],
    ids=["link", "file", "other-app", "list", "no-plist", "cut-off"],
)
def test_a_foreign_app_is_never_touched(
    mac: Mac, capsys: pytest.CaptureFixture[str], command: str, foreign: Callable[[Path], None]
) -> None:
    mac.app.parent.mkdir(parents=True)
    foreign(mac.app)
    before = sorted(mac.app.parent.rglob("*"))
    assert mac.run(command) == 1
    assert "is not this app, so it stays as it is" in capsys.readouterr().err
    assert sorted(mac.app.parent.rglob("*")) == before
    assert set(mac.programs) <= {TOOL.XCODE_SELECT}


def test_an_error_of_the_file_system_is_named(mac: Mac, capsys: pytest.CaptureFixture[str]) -> None:
    mac.home.mkdir()
    (mac.home / "Applications").write_text("a file", encoding="utf-8")
    assert mac.run("install") == 1
    assert "Applications" in capsys.readouterr().err


def test_uninstall_ends_the_app_and_removes_it_with_its_settings(mac: Mac) -> None:
    mac.run("install")
    mac.calls.clear()
    mac.failing = {TOOL.PKILL, TOOL.DEFAULTS}  # it does not run, and it has no settings
    assert mac.run("uninstall") == 0
    assert not mac.app.exists()
    assert mac.programs == [TOOL.PKILL, TOOL.DEFAULTS]
    assert mac.calls[1] == [TOOL.DEFAULTS, "delete", "swiss.dfx.agent.menu"]
    assert mac.run("uninstall") == 0
    assert mac.said[-1] == "DFX Agent is not installed."


OURS = _bundle(plistlib.dumps({"CFBundleIdentifier": "swiss.dfx.agent.menu"}))


def test_an_install_removes_the_app_under_its_former_name(mac: Mac) -> None:
    OURS(mac.former)
    assert mac.run("install") == 0
    assert (mac.app.is_dir(), mac.former.exists()) == (True, False)
    assert mac.programs == [TOOL.XCODE_SELECT, TOOL.SWIFT, TOOL.CODESIGN, TOOL.PKILL, TOOL.OPEN]
    assert f"Removed {mac.former}, the app under its former name." in mac.said
    assert TOOL.DEFAULTS not in mac.programs  # the settings belong to the identifier, which stays


def test_a_failed_build_keeps_the_app_under_its_former_name(mac: Mac) -> None:
    OURS(mac.former)
    mac.failing = {TOOL.SWIFT}
    assert mac.run("install") == 1
    assert mac.former.is_dir()


def _link_to_ours(app: Path) -> None:
    OURS(app.parent / "elsewhere")
    app.symlink_to("elsewhere")


@pytest.mark.parametrize(
    "foreign",
    [
        _link_to_ours,
        _file,
        _bundle(plistlib.dumps({"CFBundleIdentifier": "swiss.dfx.agent.menu.other"})),
        _bundle(b"no plist"),
    ],
    ids=["link", "file", "other-app", "no-plist"],
)
def test_another_app_under_the_former_name_stays_and_stops_nothing(mac: Mac, foreign: Callable[[Path], None]) -> None:
    mac.former.parent.mkdir(parents=True)
    foreign(mac.former)
    before = sorted(mac.former.parent.rglob("*"))
    assert mac.run("install") == 0
    assert mac.run("uninstall") == 0
    assert not mac.app.exists()
    assert sorted(mac.former.parent.rglob("*")) == before


@pytest.mark.parametrize("both", [False, True])
def test_uninstall_removes_the_app_under_both_names(mac: Mac, both: bool) -> None:
    OURS(mac.former)
    if both:
        OURS(mac.app)
    assert mac.run("uninstall") == 0
    assert not mac.app.exists()
    assert not mac.former.exists()
    assert mac.programs == [TOOL.PKILL, TOOL.DEFAULTS]
    assert str(mac.former) in mac.said[-1]


def test_uninstall_runs_on_a_mac_only(mac: Mac, capsys: pytest.CaptureFixture[str]) -> None:
    mac.system = "linux"
    assert mac.run("uninstall") == 1
    assert "runs on macOS only" in capsys.readouterr().err


def test_the_script_and_the_sources_name_the_app_alike() -> None:
    manifest = (PACKAGE / "Package.swift").read_text(encoding="utf-8")
    assert f'.executableTarget(name: "{TOOL.PROGRAM}"' in manifest
    assert f".macOS(.v{TOOL.MINIMUM})" in manifest
    sources = (PACKAGE / "Sources" / "MenuBar" / "Data" / "Presentation.swift").read_text(encoding="utf-8")
    assert f'static let name = "{TOOL.NAME}"' in sources


# --- the Swift sources ---

XCODE_MACRO = re.compile(r"@(?:SwiftUI\s*\.\s*)?(?:State|Entry|Animatable)\b|#Preview\b")
"""SwiftUI macros whose plugin comes only with Xcode (macOS 27), so the Command Line Tools cannot build them."""


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("@State private var a = 1", True),
        ("@SwiftUI.State var a = 1", True),
        ("@Entry var a = 1", True),
        ("@Animatable struct A {}", True),
        ('#Preview("a") {}', True),
        ("@StateObject var a = A()", False),
        ("@ViewLocal var a = 1", False),
        ("typealias ViewLocal<Value> = SwiftUI.State<Value>", False),
    ],
)
def test_the_guard_knows_the_macros_that_need_xcode(line: str, found: bool) -> None:
    assert bool(XCODE_MACRO.search(line)) is found


def test_no_source_of_the_app_needs_a_macro_of_xcode() -> None:
    sources = sorted((PACKAGE / "Sources").rglob("*.swift"))
    assert sources
    places = [
        f"{path.relative_to(PACKAGE)}:{number}: {line.strip()}"
        for path in sources
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if XCODE_MACRO.search(line)
    ]
    assert places == [], "use @ViewLocal (Sources/MenuBar/Views/ViewLocal.swift) instead of @State"


# --- the texts ---

TEXTS: dict[str, dict[str, str]] = json.loads((PACKAGE / "texts.json").read_text(encoding="utf-8"))


def _web(area: str, language: str) -> dict[str, str]:
    for folder in ("catalog", "lazy"):
        path = CATALOGS / folder / f"{area}.{language}.json"
        if path.is_file():
            found: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
            return found
    raise AssertionError(f"the web client has no catalog {area}")


def test_a_text_of_the_web_client_is_the_same_in_the_app() -> None:
    tagged = {key: entry["web"].split(":", 1) for key, entry in TEXTS.items() if "web" in entry}
    assert tagged
    for key, (area, name) in tagged.items():
        for language in ("en", "de"):
            assert TEXTS[key][language] == _web(area, language)[name], f"{key} ({language})"


def test_both_languages_have_every_text_with_the_same_placeholders() -> None:
    without_number = {"time.day-before"}  # "2 days ago" is one word in German
    for key, entry in TEXTS.items():
        assert set(entry) - {"web"} == {"en", "de"}, key
        assert all(entry.values()), key
        names = [sorted(re.findall(r"{(\w+)}", entry[language])) for language in ("en", "de")]
        assert (names[0] == names[1]) is (key not in without_number), key


def test_the_catalog_holds_exactly_the_texts_the_app_names() -> None:
    source = (PACKAGE / "Sources" / "MenuBar" / "Texts" / "Texts.swift").read_text(encoding="utf-8")
    keys = source[source.index("enum TextKey") :]
    named = re.findall(r'^    case \w+ = "([^"]+)"$', keys[: keys.index("\n}\n")], re.MULTILINE)
    assert sorted(named) == sorted(TEXTS)
