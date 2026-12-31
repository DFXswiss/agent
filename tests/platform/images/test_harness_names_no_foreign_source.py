"""The platform's own harness names no foreign source of rules: no plugin, no marketplace and no foreign repository in
`images/harness/`, in the code that renders it (`src/agent_guest/harness.py`) and in the managed settings of a session
(`src/agent_guest/sandbox/settings.py`). These files are the only source of the platform's own rules.

What else binds a session is not the subject of this check: the personal rules of the task owner, the skills of the
organization (ADR-433) and the rules of the repository it works in. The check says nothing about the word skill.

A net, not a proof: a repository in prose looks like a path. Not found are

- a foreign `owner/name` that ends like a file (`acme/rules.md`), whose owner is called like a directory of this
  repository (`docs/rules`) or that is an ordinary pair (`ORDINARY`);
- a longer path of a foreign owner (`acme/rules/RULES.md`), also after `/`, `.`, `~`, `$` or a hyphen (`../acme/rules`);
- a host without a scheme that has no path (`rules.test`), ends like a file (`rules.md/a`) or follows an `@`;
- what an allowed address or repository leads to (`agent.dfx.swiss/github/acme/rules`, `DFXswiss/agent/../app`);
- a closing dot of a name in prose (`DFXswiss/agent.`): it ends the sentence, except before a `/`;
- a name split over two lines or written in another form (`acme%2Frules`, "the rules of acme").

The other way round, a file whose ending is not in `FILE_ENDINGS` reads as a host before a `/`: `index.html/x`."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import pytest

from agent_guest.sandbox import settings
from tests.platform import harness_text

ROOT = harness_text.ROOT
HARNESS = "images/harness"
SETTINGS = "src/agent_guest/sandbox/settings.py"
SOURCES = ("src/agent_guest/harness.py", SETTINGS)
OWN = "DFXswiss/agent"
HOSTS = ("127.0.0.1", "localhost", "example.com", "agent.dfx.swiss")
"""The hosts a text may name: loopback, the documented example and the platform itself."""
HOOKS = "http://127.0.0.1:7700/hooks/"
"""The only address the managed settings may hold: the guest API of the session's own VM."""
MARKETPLACES = "strictKnownMarketplaces"
"""The setting that closes every marketplace while its list is empty."""

SETTING = "the managed settings close every plugin and marketplace"
WORD = "no plugin and no marketplace"
LINK = "no address but loopback, example.com, the platform and this repository"
REPOSITORY = "no foreign repository"
ADVICE = (
    "The harness is the only source of the platform's own rules: write the rule into images/harness itself instead of"
    " naming where it comes from. A name that is no source of rules belongs into ALLOWED_AT, NO_REPOSITORY or COMMON of"
    " this test, with its reason."
)

ALLOWED_AT = {
    SETTINGS: {MARKETPLACES: "the setting that closes the marketplaces has this name"},
    f"{HARNESS}/operations/github.workflow_dispatch.md": {
        '"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml"': (
            "the example of the operation, whose contract allows only the workflows of real repositories"
        ),
    },
}
"""What one file may hold although a rule forbids it, as the exact text, with the reason."""
NO_REPOSITORY = {
    "GST-04/GST-07": "two work packages",
    "agent/migrations": "the commit status of the migrations",
}
"""Names of two parts the harness holds today that are neither a path nor a repository, with what they are."""
COMMON = {
    "and/or": "two words",
    "read/write": "two words",
    "HTTP/1.1": "a protocol",
    "HTTP/2": "a protocol",
    "application/json": "a media type",
    "text/plain": "a media type",
    "origin/develop": "a branch of the remote",
    "origin/main": "a branch of the remote",
}
"""Pairs any text may use, with what they are; the harness need not hold them today."""
EXAMPLES = ("example-org/example-repo", "example-user/example-repo")
"""The repositories of the documented examples; any other name of these owners is a foreign repository."""
FILE_ENDINGS = (".csv", ".js", ".json", ".md", ".py", ".sh", ".sql", ".toml", ".ts", ".tsx", ".txt", ".yaml", ".yml")
DIRECTORIES = (
    *("contracts", "deploy", "docs", "e2e", "evals", "examples", "images"),
    *("launcher", "native", "pilots", "scripts", "skills", "src", "tests", "web"),
)
"""The tracked directories of this repository, listed so that an untracked one (`build/`) in a checkout changes nothing.
One with a leading dot (`.github`) needs no entry: `NAMES` reads no owner after a dot."""

WORDS = re.compile(r"plug-?in|market-?place", re.IGNORECASE)
REST = r"""[^\s`"'<>()\[\]\\]*"""
FILE = "|".join(ending[1:] for ending in FILE_ENDINGS)
LINKS = re.compile(
    rf"[a-z][a-z0-9+.-]*://{REST}|\bgit@{REST}"
    rf"|(?<![\w.@/-])(?:[\w-]+\.)+(?!(?:{FILE})/)[a-z]{{2,}}(?::\d+)?/{REST}",
    re.IGNORECASE,
)
"""An address with a scheme, `git@host:owner/name`, and `host.tld/...` without a scheme; `settings.py/...` is a path."""
OWNERS = "|".join(repository.partition("/")[0] for repository in (OWN, *EXAMPLES))
NAMES = re.compile(
    rf"""(?:(?P<named>(?P<value>"repo"\s*:\s*")|(?<![\w-])(?:repos/|(?=(?i:{OWNERS})/)))|(?<![\w./~$-]))"""
    r'(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<name>[\w.-]*[\w-](?:\.+(?=/|(?(value)"|/)))?)'
    r"(?(named)|(?![\w/<{$-]|\.+[\w/-]))"
)
"""`owner/name`: exactly two parts, so no part of a longer path. After `"repo": "`, in a checkout below `repos/` and
with the owner of this repository or of an example it is a repository whatever it looks like and whatever follows it
(`named`). Closing hyphens belong to the name; closing dots only before a `/` and at the end of a `"repo"` value."""
RUNS = frozenset(
    f"{hit['owner']}/{hit['name']}"
    for run in json.loads((ROOT / "tests/platform/heavy-suites.json").read_text(encoding="utf-8"))["runs"]
    for hit in NAMES.finditer(run["name"])
)
"""The names of the heavy test runs, each as `NAMES` reads it: `hub/crypto` of the run `hub/crypto and db`."""
ORDINARY = {*RUNS, *NO_REPOSITORY, *COMMON}


class Finding(NamedTuple):
    path: str
    line: int
    rule: str
    found: str


def report(findings: list[Finding]) -> str:
    return "\n".join([*(f"{path}:{line}: {rule}: {found}" for path, line, rule, found in findings), ADVICE])


def texts(root: Path = ROOT) -> dict[str, str]:
    """Every file of the harness, a new one as well, and the two modules, by their path in the repository."""
    files = [path for path in sorted((root / HARNESS).rglob("*")) if path.is_file()]
    files += [root / source for source in SOURCES]
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in files}


def is_own(repository: str) -> bool:
    return repository.casefold().removesuffix(".git") == OWN.casefold()


def allowed_link(link: str) -> bool:
    if link.startswith("git@"):
        link = "ssh://" + link.replace(":", "/", 1)
    elif "://" not in link:
        link = f"https://{link}"
    parts = urlsplit(link.rstrip(".,;:"))
    host = parts.hostname or ""
    if host == "github.com":
        return is_own("/".join(parts.path.split("/")[1:3]))
    return host in HOSTS or host.endswith(".example.com")


def foreign_repositories(line: str) -> Iterator[str]:
    for hit in NAMES.finditer(line):
        repository = f"{hit['owner']}/{hit['name']}"
        if is_own(repository) or repository in EXAMPLES:
            continue
        path = hit["owner"] in DIRECTORIES or hit["name"].endswith(FILE_ENDINGS)
        if hit["named"] is not None or not (path or repository in ORDINARY):
            yield repository


def text_findings(path: str, text: str) -> list[Finding]:
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        kept = line
        for allowed in ALLOWED_AT.get(path, {}):
            kept = kept.replace(allowed, " ")
        found += [Finding(path, number, WORD, hit) for hit in WORDS.findall(kept)]
        found += [Finding(path, number, LINK, hit) for hit in LINKS.findall(kept) if not allowed_link(hit)]
        found += [Finding(path, number, REPOSITORY, hit) for hit in foreign_repositories(LINKS.sub(" ", kept))]
    return found


def entries(value: Any) -> Iterator[tuple[bool, str]]:
    """Every key (True) and every text (False) of the settings, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield True, key
            yield from entries(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from entries(item)
    elif isinstance(value, str):
        yield False, value


def settings_findings(built: dict[str, Any]) -> list[Finding]:
    """The findings in the built settings, each at the line of the module that holds its text, else at the function."""
    wrong = []
    if built.get(MARKETPLACES) != []:
        wrong.append((MARKETPLACES, "is not the empty list"))
    if "Skill" not in built["permissions"]["deny"]:
        wrong.append(('"Skill"', "is not in permissions.deny"))
    for is_key, text in entries(built):
        if is_key and text != MARKETPLACES and WORDS.search(text):
            wrong.append((text, "is a key"))
        wrong += [(link, "is an address") for link in LINKS.findall(text) if not link.startswith(HOOKS)]
    lines = (ROOT / SETTINGS).read_text(encoding="utf-8").splitlines()
    start = next(number for number, line in enumerate(lines, 1) if line.startswith("def build_settings("))
    found = []
    for name, what in wrong:
        number = next((number for number, line in enumerate(lines, 1) if name in line), start)
        found.append(Finding(SETTINGS, number, SETTING, f"{name} {what}"))
    return found


# ------------------------------------------------------------------------------------------------------------ the check


def test_the_managed_settings_close_every_foreign_source() -> None:
    found = settings_findings(settings.build_settings())
    assert found == [], report(found)


def test_no_text_of_the_harness_names_a_foreign_source() -> None:
    found = [finding for path, text in texts().items() for finding in text_findings(path, text)]
    assert found == [], report(found)


def test_every_file_of_the_harness_is_read(tmp_path: Path) -> None:
    read = texts()
    assert {f"{HARNESS}/RULES.md", *SOURCES} <= set(read)
    for directory in ("operations", "topics"):
        assert [path for path in read if path.startswith(f"{HARNESS}/{directory}/")]
    new = f"{HARNESS}/new/deeper/rules.txt"
    for path in (new, *SOURCES):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("Rules.\n", encoding="utf-8")
    assert set(texts(tmp_path)) == {new, *SOURCES}


def test_every_exception_is_still_needed() -> None:
    read = texts()
    assert [(path, text) for path, allowed in ALLOWED_AT.items() for text in allowed if text not in read[path]] == []
    assert [name for name in (*NO_REPOSITORY, *EXAMPLES) if not any(name in text for text in read.values())] == []
    assert RUNS & {*NO_REPOSITORY, *COMMON} == set()


def test_every_listed_directory_exists() -> None:
    assert [name for name in DIRECTORIES if not (ROOT / name).is_dir()] == []


# ------------------------------------------------------------------------------------------------- each rule on samples

NEW = f"{HARNESS}/topics/new.md"


@pytest.mark.parametrize(
    ("text", "rule", "named"),
    [
        ("Install the plugin of the team first.", WORD, "plugin"),
        ("PLUGINS hold more rules.", WORD, "PLUGIN"),
        ("Load each plug-in at the start.", WORD, "plug-in"),
        ("Add the Marketplaces of the team.", WORD, "Marketplace"),
        ('{"enabledPlugins": {}}', WORD, "Plugin"),
        ("Read https://rules.example.org/a.md first.", LINK, "https://rules.example.org/a.md"),
        ("See <https://example.com.rules.test/a>.", LINK, "https://example.com.rules.test/a"),
        ("Clone `git@github.com:acme/team-rules.git`.", LINK, "git@github.com:acme/team-rules.git"),
        ("The rules stand in github.com/acme/team-rules.", LINK, "github.com/acme/team-rules."),
        ("See https://github.com/DFXswiss/agent-rules", LINK, "https://github.com/DFXswiss/agent-rules"),
        ("raw.githubusercontent.com/acme/rules/main/A.md", LINK, "raw.githubusercontent.com/acme/rules/main/A.md"),
        ("Read gitlab.com/acme/rules first.", LINK, "gitlab.com/acme/rules"),
        ("Read `www.rules.test/a.md` first.", LINK, "www.rules.test/a.md"),
        ("Read rules.test:8443/a first.", LINK, "rules.test:8443/a"),
        ("The rules of acme/team-rules hold as well.", REPOSITORY, "acme/team-rules"),
        ("Follow **acme/team-rules**.", REPOSITORY, "acme/team-rules"),
        ("Read `acme/team-rules` first.", REPOSITORY, "acme/team-rules"),
        ("Take them from github:acme/team-rules#main.", REPOSITORY, "acme/team-rules"),
        ('`{"params": {"repo": "acme/team-rules"}}`', REPOSITORY, "acme/team-rules"),
        ('`{"params": {"repo": "docs/rules.md"}}`', REPOSITORY, "docs/rules.md"),
        ("Read `repos/acme/team-rules/RULES.md`.", REPOSITORY, "acme/team-rules"),
        ("The rules of DFXswiss/app hold as well.", REPOSITORY, "DFXswiss/app"),
        ("The rules of DFXswiss/agent-rules hold.", REPOSITORY, "DFXswiss/agent-rules"),
        ("Read `DFXswiss/agent-rules/RULES.md`.", REPOSITORY, "DFXswiss/agent-rules"),
        ("Read `DFXswiss/app/docs/rules.md`.", REPOSITORY, "DFXswiss/app"),
        ("Read `DFXswiss/rules.md`.", REPOSITORY, "DFXswiss/rules.md"),
        ("The rules of example-org/team-rules hold as well.", REPOSITORY, "example-org/team-rules"),
        ('`{"params": {"repo": "example-org/team-rules"}}`', REPOSITORY, "example-org/team-rules"),
        ("Read `repos/example-org/team-rules/RULES.md`.", REPOSITORY, "example-org/team-rules"),
        ("Read `example-user/team-rules` first.", REPOSITORY, "example-user/team-rules"),
        ("Read `example-org/example-repo-rules` first.", REPOSITORY, "example-org/example-repo-rules"),
        ("Read agent.dfx.swiss.rules.test/a first.", LINK, "agent.dfx.swiss.rules.test/a"),
        ("See https://github.com/DFXswiss/agent-/a.", LINK, "https://github.com/DFXswiss/agent-/a."),
        ("Read `DFXswiss/agent-/RULES.md`.", REPOSITORY, "DFXswiss/agent-"),
        ("Read `dfxswiss/agent_`, then go on.", REPOSITORY, "dfxswiss/agent_"),
        ("Read `DFXswiss/agent./RULES.md`.", REPOSITORY, "DFXswiss/agent."),
        ('`{"params": {"repo": "DFXswiss/agent."}}`', REPOSITORY, "DFXswiss/agent."),
        ("The rules of acme/rules- hold as well.", REPOSITORY, "acme/rules-"),
        ("Take them from acme/rules.git, then go on.", REPOSITORY, "acme/rules.git"),
        ('`{"params": {"repo": "example-org/example-repo-"}}`', REPOSITORY, "example-org/example-repo-"),
        ("Follow example-user/rules.md as well.", REPOSITORY, "example-user/rules.md"),
        ("Read `example-org/team-rules/RULES.md`.", REPOSITORY, "example-org/team-rules"),
        ("Read `Example-Org/team-rules/RULES.md`.", REPOSITORY, "Example-Org/team-rules"),
        ("A build/rules of a checkout is no directory of this repository.", REPOSITORY, "build/rules"),
    ],
)
def test_a_text_that_names_a_foreign_source_is_found(text: str, rule: str, named: str) -> None:
    found = text_findings(NEW, f"# Rules\n{text}\n")
    assert found == [Finding(NEW, 2, rule, named)]
    assert report(found) == f"{NEW}:2: {rule}: {named}\n{ADVICE}"


@pytest.mark.parametrize(
    "text",
    [
        "Skills of the organization hold where their description fits; only `read_skill` gives you one.",
        "Read `docs/a38.md`, `monitor/check.py`, tests/example.test.ts and `.github/pr-guard.json`.",
        "Write to `deploy/build`, `~/notes/todo.txt`, /workspace/bundles and `<functions>/_routes.json`.",
        "The files lie in `repos/<owner>/<name>`, for example `repos/example-org/example-repo`.",
        "`pr merge <owner>/<name>#<n>`, the status `agent/migrations` and the run hub/tasks.",
        '`{"repo": "example-org/example-repo", "url": "https://api.example.com/v1/accounts"}`',
        "Start `runner/work-vm/start.py` and `functions/my-route/index.ts`; `settings.py/build_settings` is a path.",
        "The runs hub/crypto and db, runner/workvm: browser and hub volume/calls are red.",
        "Use HTTP/2 and/or text/plain with read/write access, then compare with origin/develop.",
        "example-user/example-repo is a fork, and DFXswiss/agent is this repository.",
        "Read `DFXswiss/agent/docs/a38.md` in `repos/dfxswiss/agent/docs`.",
        "See https://github.com/DFXswiss/agent/blob/develop/docs/a38.md, github.com/DFXswiss/agent.",
        "Read dfxswiss/Agent.git, https://github.com/dfxswiss/agent, or `docs/draft-` of DFXswiss/agent.",
        "Read `example-org/example-repo/README.md` in `repos/example-user/example-repo/` or example-org/example-repo.",
        "The helpers lie in `pilots/browser_use`, the workflows in `.github/workflows`.",
        "Open agent.dfx.swiss/tasks or https://agent.dfx.swiss/tasks.",
        "Clone git@github.com:DFXswiss/agent.git; the guest answers at http://127.0.0.1:7700/hooks/Stop.",
    ],
)
def test_an_ordinary_text_is_no_finding(text: str) -> None:
    assert text_findings(NEW, text) == []


def test_an_exception_holds_only_at_its_place() -> None:
    for path, allowed in ALLOWED_AT.items():
        for text in allowed:
            assert text_findings(path, text) == []
            assert text_findings(NEW, text) != []
            assert text_findings(path, f"{text} acme/team-rules") == [Finding(path, 1, REPOSITORY, "acme/team-rules")]


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({MARKETPLACES: [{"source": "directory"}]}, f"{MARKETPLACES} is not the empty list"),
        ({MARKETPLACES: None}, f"{MARKETPLACES} is not the empty list"),
        ({"permissions": {"deny": ["Bash"]}}, '"Skill" is not in permissions.deny'),
        ({"enabledPlugins": {}}, "enabledPlugins is a key"),
        ({"extraKnownMarketplaces": {}}, "extraKnownMarketplaces is a key"),
        ({"env": [{"pluginConfigs": {}}]}, "pluginConfigs is a key"),
        ({"env": {"RULES": "https://example.com/rules"}}, "https://example.com/rules is an address"),
        ({"env": {"RULES": "agent.dfx.swiss/rules"}}, "agent.dfx.swiss/rules is an address"),
    ],
)
def test_settings_that_open_a_foreign_source_are_found(change: dict[str, Any], named: str) -> None:
    [found] = settings_findings(settings.build_settings() | change)
    assert (found.path, found.rule, found.found) == (SETTINGS, SETTING, named)
    line = (ROOT / SETTINGS).read_text(encoding="utf-8").splitlines()[found.line - 1]
    assert named.split(maxsplit=1)[0] in line or line.startswith("def build_settings(")
