"""U-HUB-hygiene and U-RUN-hygiene (R-P.9): no coverage exclusions, internal names, private addresses, local paths
or secrets in any new platform path (docs/platform/spec/07-testing.md section 3, CONTRIBUTING.md).

Literals that would match the checks are assembled at run time, so this file passes its own scan. Internal host
and account names are listed only as SHA-256 digests: this repository is public and must not spell them.
"""

from __future__ import annotations

import hashlib
import ipaddress
import itertools
import operator
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# Every path the platform packages create (ADR-001); legacy paths are covered by the legacy tests.
SCANNED = (
    "src/agent_hub",
    "src/agent_runner",
    "src/agent_guest",
    "src/agent_doubles",
    "src/agent_platform",
    "tests/platform",
    "docs/platform",
    "contracts",
    "scripts",
    "images",
    "deploy/monitoring",
    "web",
    "e2e/platform",
    "Makefile",
    ".coveragerc-platform",
    ".github/workflows",
)
WORKFLOW_PREFIX = "platform-"
SKIPPED_DIRS = frozenset(
    {"node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "test-results"}
)
SKIPPED_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".cast", ".gz", ".tar"})
CODE_SUFFIXES = frozenset(
    {".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".json"}
)
CODE_NAMES = frozenset({"Makefile"})

# SHA-256 (first 32 hex digits) of lower-cased internal host and account names.
FORBIDDEN_NAME_DIGESTS = frozenset(
    {
        "8f602d722ef3f523bd5aaf207c8222c9",
        "430629fb228e83bd1b88bb4aabc11c5d",
        "aa1885fa44353225a7640b99902be01b",
        "86a93c2a921e49509147ccb56985ecf5",
        "6057ead53f778af9843f2f2f58e0494f",
        "293f57ad344129ea8e70d6c9609c53f7",
        "c6e00751a13c85cb5e7f4fc8ed70c187",
        "0763b652c49e388875387249986c7ee0",
        "d864ad2dbc304f7e0a73555bb196dd4b",
        "4d194df9104edefb4d862f9b71a98e69",
    }
)

_COVER = "pra" + "gma"
PRAGMA_RE = re.compile(
    "|".join(
        (
            # coverage.py's own default exclusion pattern (also without colon or blanks)
            r"#\s*(" + _COVER + r")[:\s]?\s*(no)\s*(cover|branch)",
            "istanbul" + r"\s+ignore",
            r"\b(v8|c8)" + r"\s+ignore",
            r"#\s*type:\s*ignore(?!\[)",
            r"#\s*noqa(?!:)",
        )
    ),
    re.IGNORECASE,
)
LOCAL_HOST_RE = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9-]*" + r"\.local\b(?![-.]?[A-Za-z0-9])")
IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.]*\d)")
HOME_RE = re.compile("/" + "Users" + r"/[A-Za-z0-9_.-]")
PROFILE_RE = re.compile("claude" + r"-abo\d")
TOKEN_RE = re.compile(
    "|".join(
        (
            r"\bgh[pousr]" + r"_[A-Za-z0-9]{20,}",
            "github" + r"_pat_[A-Za-z0-9_]{20,}",
            "sk-" + r"ant-[A-Za-z0-9_-]{20,}",
            "sk-" + r"or-v1-[A-Za-z0-9]{20,}",
            r"\bAK" + r"IA[0-9A-Z]{16}\b",
            "-----BEGIN " + r"[A-Z ]*PRIVATE KEY-----",
            r"\bxox" + r"[abposr]-[A-Za-z0-9-]{10,}",
        )
    )
)


# What a text must hold for a pattern above to match at all. The scan reads every file of the platform (about 27 000
# files and 147 MB on 2026-12-24, 30 s of one core and the longest test of the light check), and nearly none of them
# holds any of these, so `text_findings` asks for them first and runs a pattern only on a text that holds one. Each is
# a literal part of every alternative of its pattern, so a text without it cannot match: the result is the same
# (`test_the_marks_change_no_finding` compares with `reference_findings`, the scan without them).
LOCAL_HOST_MARK = "." + "local"
TOKEN_MARKS = (
    *("gh" + letter + "_" for letter in "pousr"),
    "github" + "_pat_",
    "sk-" + "ant-",
    "sk-" + "or-v1-",
    "AK" + "IA",
    "-----BEGIN ",
    "xo" + "x",
)
PRAGMA_MARKS = (
    ("#", _COVER),
    ("istanbul", "ignore"),
    ("v8", "ignore"),
    ("c8", "ignore"),
    ("#", "type:", "ignore"),
    ("#", "no" + "qa"),
)
"""Lower case: `PRAGMA_RE` ignores case (`_may_hold_pragma`). One entry per alternative of the pattern (two for the
one that reads two names): the literal parts a text must hold, all of them, for that alternative to match. A text
that holds the word of the second part alone, as thousands of files do, is no longer read by the pattern."""
_FORBIDDEN_NAME_PREFIXES = frozenset(bytes.fromhex(digest) for digest in FORBIDDEN_NAME_DIGESTS)
"""The digests as bytes: the first 16 bytes of a SHA-256 are its first 32 hex digits."""
_DIGITS = b"0123456789"
_NO_WORD_TO_BLANK = bytes(byte if chr(byte) in "abcdefghijklmnopqrstuvwxyz0123456789" else 32 for byte in range(256))
"""Every byte that is no lower-case letter and no digit of ASCII becomes a blank (`_words`)."""
NO_NAMES_KEPT = 400_000
"""How many candidates the scan remembers as no internal name, so their digest is not computed again in the next
file: the files share most of their words and pairs of words. Remembered is only what a digest showed to be no name,
so nothing is ever left out of a finding; the bound keeps the memory of a test worker small (some tens of MiB)."""
_NO_NAMES: set[bytes] = set()
"""With every candidate it also holds that candidate without its trailing digits (`name_findings` adds both or
neither, `test_the_memory_of_no_names_holds_the_stripped_candidates`)."""
IPV4_MARK = re.compile(r"\.\d{1,3}\.\d{1,3}\.\d")
"""Three dots with one to three digits between them and a digit after the last: part of every match of `IPV4_RE`.
It starts with a literal, so the search goes from dot to dot instead of asking the pattern at every character."""
IPV6_MARK = re.compile(r":[0-9A-Fa-f]{0,4}:")
"""Two colons with at most four hex digits between them: part of every match of `IPV6_RE`, and found much faster."""
IPV6_INTERNAL_MARK = re.compile(r"[Ff][C-Ec-e][0-9A-Fa-f]{2}:")
"""How every match of `IPV6_RE` begins that is an address of `FORBIDDEN_IPV6_NETS`: both networks lie in the top
sixteenth of the address space, so the first group of such an address is written with all four hex digits, an f
and then c, d or e (c and d for the unique-local addresses, e for the link-local ones), and the pattern has a colon
after its first group. A text without it holds no finding of `IPV6_RE`, whatever else that pattern matches there
(times of day, the double colon of other languages, documentation addresses)."""


def _net(first: int, second: int, third: int, prefix: int) -> ipaddress.IPv4Network:
    """Network from octets, so that no address literal appears in this file."""
    return ipaddress.IPv4Network((ipaddress.IPv4Address(bytes((first, second, third, 0))), prefix))


# PROJECT rule: no IP addresses except loopback, the unspecified address and the documentation networks.
ALLOWED_IPV4_NETS = (
    _net(127, 0, 0, 8),  # loopback
    _net(0, 0, 0, 32),  # unspecified (bind all)
    _net(192, 0, 2, 24),  # RFC 5737 TEST-NET-1
    _net(198, 51, 100, 24),  # RFC 5737 TEST-NET-2
    _net(203, 0, 113, 24),  # RFC 5737 TEST-NET-3
)
# Public addresses the specification names as test targets (07-testing.md section 2.3, ATK egress probes).
ALLOWED_IPV4 = frozenset({ipaddress.IPv4Address(bytes((1, 1, 1, 1)))})
# IPv6: unique-local and link-local addresses name internal networks.
FORBIDDEN_IPV6_NETS = (ipaddress.IPv6Network("fc" + "00::/7"), ipaddress.IPv6Network("fe" + "80::/10"))
IPV6_RE = re.compile(r"(?<![\w:.])([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(?![\w:])")


def name_findings(text: str) -> list[str]:
    """Internal names by digest: each word, and each two neighbouring words written together (a name spelled with a
    blank, as in a concept quotation, KOR-38)."""
    words = _words(text)
    tokens = set(words)
    tokens.update(map(operator.add, words, itertools.islice(words, 1, None)))
    # Nearly every text names none: one digest per distinct candidate of the whole text says so, instead of two per
    # token, and a candidate another text already showed to be no name needs none. A remembered token needs no look
    # at its form without trailing digits either: the memory holds that form with it. Only a text that names one is
    # read token by token, for the same findings as before.
    unknown = tokens - _NO_NAMES
    unknown |= {token.rstrip(_DIGITS) for token in unknown} - _NO_NAMES
    if not any(_forbidden_name(candidate) for candidate in unknown):
        if len(_NO_NAMES) < NO_NAMES_KEPT:
            _NO_NAMES.update(unknown)
        return []
    found = []
    for token in tokens:
        for candidate in {token, token.rstrip(_DIGITS)}:
            if _forbidden_name(candidate):
                found.append(f"internal name (digest of {candidate[:2].decode()}…)")
    return found


def _words(text: str) -> list[bytes]:
    """The words of `[a-z0-9]+` in the lower-cased text, in their order, as bytes: what `re.findall` returns for
    that pattern, read four times faster. The text is lower-cased as text (outside ASCII that yields letters of
    ASCII, a capital I with a dot for one), then every byte of its UTF-8 that is no letter and no digit of ASCII
    becomes a blank - every byte of a character outside ASCII is one - and the blanks split it."""
    return text.lower().encode("utf-8", "surrogatepass").translate(_NO_WORD_TO_BLANK).split()


def _forbidden_name(candidate: bytes) -> bool:
    return hashlib.sha256(candidate).digest()[:16] in _FORBIDDEN_NAME_PREFIXES


def address_findings(text: str) -> list[str]:
    found = []
    for literal in IPV4_RE.findall(text) if IPV4_MARK.search(text) else ():
        try:
            v4 = ipaddress.IPv4Address(literal)
        except ValueError:
            continue
        if v4 not in ALLOWED_IPV4 and not any(v4 in net for net in ALLOWED_IPV4_NETS):
            found.append(f"IP address {literal}")
    for literal in IPV6_RE.findall(text) if IPV6_MARK.search(text) and IPV6_INTERNAL_MARK.search(text) else ():
        try:
            v6 = ipaddress.IPv6Address(literal)
        except ValueError:
            continue
        if any(v6 in net for net in FORBIDDEN_IPV6_NETS):
            found.append(f"IP address {literal}")
    return found


def reference_addresses(text: str) -> list[str]:
    """`address_findings` without the marks of `IPV4_RE` and `IPV6_RE` (`reference_findings`)."""
    found = []
    for literal in IPV4_RE.findall(text):
        try:
            v4 = ipaddress.IPv4Address(literal)
        except ValueError:
            continue
        if v4 not in ALLOWED_IPV4 and not any(v4 in net for net in ALLOWED_IPV4_NETS):
            found.append(f"IP address {literal}")
    for literal in IPV6_RE.findall(text):
        try:
            v6 = ipaddress.IPv6Address(literal)
        except ValueError:
            continue
        if any(v6 in net for net in FORBIDDEN_IPV6_NETS):
            found.append(f"IP address {literal}")
    return found


def text_findings(text: str, *, code: bool) -> list[str]:
    """Every violation in one file's text; `code` enables the coverage-pragma rule."""
    found = name_findings(text) + address_findings(text)
    checks: list[tuple[re.Pattern[str], str]] = []
    if LOCAL_HOST_MARK in text:
        checks.append((LOCAL_HOST_RE, "local host name"))
    checks += [(HOME_RE, "home path"), (PROFILE_RE, "profile name")]
    if any(mark in text for mark in TOKEN_MARKS):
        checks.append((TOKEN_RE, "token pattern"))
    if code and _may_hold_pragma(text):
        checks.append((PRAGMA_RE, "coverage or lint exclusion"))
    for pattern, label in checks:
        found += [f"{label}: {match.group(0)[:24]}" for match in pattern.finditer(text)]
    return found


def _may_hold_pragma(text: str) -> bool:
    """Whether `PRAGMA_RE` can match in `text`. The pattern ignores case, and outside ASCII that is more than lower
    case (a dotless i matches an i), so only an ASCII text is asked for the marks; any other text is always read."""
    if not text.isascii():
        return True
    lowered = text.lower()
    return any(all(part in lowered for part in parts) for parts in PRAGMA_MARKS)


def reference_findings(text: str, *, code: bool) -> list[str]:
    """`text_findings` without the marks and without the short way of `name_findings`: every digest of every token
    and every pattern on every text, as the scan read each file before. The tests compare the two."""
    found = []
    words = re.findall(r"[a-z0-9]+", text.lower())
    for token in set(words) | {first + second for first, second in itertools.pairwise(words)}:
        for candidate in {token, token.rstrip("0123456789")}:
            if hashlib.sha256(candidate.encode()).hexdigest()[:32] in FORBIDDEN_NAME_DIGESTS:
                found.append(f"internal name (digest of {candidate[:2]}…)")
    found += reference_addresses(text)
    checks = [(LOCAL_HOST_RE, "local host name"), (HOME_RE, "home path"), (PROFILE_RE, "profile name")]
    checks.append((TOKEN_RE, "token pattern"))
    if code:
        checks.append((PRAGMA_RE, "coverage or lint exclusion"))
    for pattern, label in checks:
        found += [f"{label}: {match.group(0)[:24]}" for match in pattern.finditer(text)]
    return found


def is_code(path: Path) -> bool:
    return path.suffix in CODE_SUFFIXES or path.name in CODE_NAMES


def scanned_files(root: Path) -> Iterator[Path]:
    for entry in SCANNED:
        top = root / entry
        if top.is_file():
            yield top
            continue
        # `os.walk` leaves the skipped directories out before it reads them, and only the names of the files it keeps
        # become a `Path`: the scan reads some 30 000 files, so what it asks of each one counts
        for folder, folders, names in os.walk(top):
            folders[:] = sorted(name for name in folders if name not in SKIPPED_DIRS)
            workflows = entry == ".github/workflows"
            for name in sorted(names):
                if os.path.splitext(name)[1] in SKIPPED_SUFFIXES:  # noqa: PTH122 - no `Path` for a skipped file
                    continue
                if workflows and not name.startswith(WORKFLOW_PREFIX):
                    continue
                path = Path(folder, name)
                if path.is_file():
                    yield path


def scan(root: Path) -> list[str]:
    problems = []
    for path in scanned_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        problems += [f"{path.relative_to(root)}: {item}" for item in text_findings(text, code=is_code(path))]
    return problems


def test_new_paths_are_clean() -> None:
    assert scan(REPO_ROOT) == []


BYTECODE_RE = re.compile(r"(^|/)__pycache__/|\.py[cod]$")


def tracked_bytecode(root: Path) -> list[str]:
    """Compiled Python files in the git index of `root` (#348 committed `src/agent_runner/crypto/__pycache__`)."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True)
    return [name for name in listed.stdout.split("\0") if BYTECODE_RE.search(name)]


def test_no_bytecode_is_tracked() -> None:
    assert tracked_bytecode(REPO_ROOT) == []


def test_gitignore_keeps_bytecode_out() -> None:
    names = [
        "src/agent_runner/crypto/__pycache__/aead.cpython-312.pyc",
        "src/agent_runner/crypto/log/__pycache__/batch.cpython-312.pyc",
        "scripts/affected_tests.pyc",
    ]
    done = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", "--", *names],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout.splitlines() == names


def test_tracked_bytecode_is_found(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name in ("a.py", "pkg/__pycache__/a.cpython-312.pyc", "pkg/__pycache__/notes.txt", "b.pyo", "c.pyd"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "."], check=True)
    assert tracked_bytecode(tmp_path) == [
        "b.pyo",
        "c.pyd",
        "pkg/__pycache__/a.cpython-312.pyc",
        "pkg/__pycache__/notes.txt",
    ]


def test_scan_sees_the_platform_files() -> None:
    names = {path.relative_to(REPO_ROOT).as_posix() for path in scanned_files(REPO_ROOT)}
    assert "tests/platform/test_hygiene.py" in names
    assert "Makefile" in names
    assert not any(name.startswith(".github/workflows/test") for name in names)


# Positive samples are built at run time so that they never appear literally in a scanned file.
DOT = "."


PRAGMAS = (
    "# " + _COVER + ": no cover",
    "# " + _COVER + " no cover",
    "#" + _COVER + ":nocover",
    "# " + _COVER.upper() + ": NO BRANCH",
    "/* istanbul" + " ignore next */",
    "/* v8" + " ignore next */",
    "/* c8" + " ignore next */",
    "x = 1  # type" + ": ignore",
    "x = 1  # no" + "qa",
)


@pytest.mark.parametrize("sample", PRAGMAS)
def test_pragmas_are_found_in_code_only(sample: str) -> None:
    assert text_findings(sample, code=True)
    assert text_findings(sample, code=False) == []


SPECIFIC_IGNORES = ("x = 1  # type" + ": ignore[attr-defined]", "x = 1  # no" + "qa: E501")


@pytest.mark.parametrize("sample", SPECIFIC_IGNORES)
def test_specific_ignores_are_allowed(sample: str) -> None:
    assert text_findings(sample, code=True) == []


TOKENS = (
    *("gh" + letter + "_" + "a" * 24 for letter in "pousr"),
    "github" + "_pat_" + "b" * 24,
    "sk-" + "ant-" + "c" * 24,
    "sk-" + "or-v1-" + "d" * 24,
    "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    *("xox" + letter + "-" + "1" * 12 for letter in "abposr"),
)
"""A match of every alternative of `TOKEN_RE`, with every letter its two classes allow."""
IPV4_VIOLATIONS = (
    "10" + DOT + "1.2.3",
    "192" + DOT + "168.1.20",
    "172" + DOT + "20.0.1",
    "169" + DOT + "254.1.1",
    "100" + DOT + "64.0.9",
    "8" + DOT + "8.4.4",
)
IPV6_VIOLATIONS = (
    "fd" + "12:3456::1",
    "fe" + "80::1%en0",
    "fc" + "00::",
    "x=FE" + "BF:0:0:0:0:0:0:1,",
    "fd" + "ff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
)
"""Among them the first and the last address of the forbidden networks, and one in capitals between other signs."""
VIOLATIONS = (
    "ssh runner" + DOT + "local",
    *IPV4_VIOLATIONS,
    *IPV6_VIOLATIONS,
    "/" + "Users/someone/x",
    "claude" + "-abo2",
    *TOKENS,
)


@pytest.mark.parametrize("sample", VIOLATIONS)
def test_violations_are_found(sample: str) -> None:
    assert text_findings(sample, code=False)


def test_names_are_matched_by_digest() -> None:
    digest_of = {"8f602d722ef3f523bd5aaf207c8222c9"}
    assert digest_of <= FORBIDDEN_NAME_DIGESTS
    assert name_findings("nothing internal here") == []
    assert name_findings("".join(chr(c) for c in (100, 102, 120, 53, 48, 48)))  # spelled by code point
    assert name_findings("".join(chr(c) for c in (100, 102, 120, 112, 114, 100, 49)))  # trailing digits stripped
    assert name_findings("".join(chr(c) for c in (68, 70, 88, 32, 53, 48, 48)))  # two words, upper case
    assert name_findings("".join(chr(c) for c in (100, 102, 120, 32, 115, 116, 117, 102, 102)))  # two words


ALLOWED_TEXTS = (
    "127.0.0.1:8788",
    "0.0.0.0",
    "192.0.2.10 and 198.51.100.7 and 203.0.113.9 (RFC 5737)",
    "2001:db8::1 (RFC 3849)",
    "::1 and 127.0.0.53",
    "1.1.1.1:443 (attack-suite egress probe)",
    "12:30:45.123 and std::vector and ::7700",
    "localhost and example.localhost",
    "~/.local/share/agent-runner",
    "version 1.2.3",
    "999.1.1.1",
    "runner device, hub device",
)


@pytest.mark.parametrize("sample", ALLOWED_TEXTS)
def test_allowed_texts(sample: str) -> None:
    assert text_findings(sample, code=True) == []


NAMES = tuple(
    "".join(chr(c) for c in points)
    for points in (
        (100, 102, 120, 53, 48, 48),
        (100, 102, 120, 112, 114, 100, 49),
        (68, 70, 88, 32, 53, 48, 48),
        (100, 102, 120, 32, 115, 116, 117, 102, 102),
    )
)
"""The names of `test_names_are_matched_by_digest`, spelled by code point."""
DOTLESS = chr(0x131)
"""A dotless i: under `re.IGNORECASE` it matches an i, and `str.lower` leaves it as it is."""
SAMPLES = (
    *PRAGMAS,
    *SPECIFIC_IGNORES,
    *VIOLATIONS,
    *ALLOWED_TEXTS,
    *NAMES,
    *(sample.upper() for sample in (*PRAGMAS, *VIOLATIONS, *NAMES)),
    *(sample.replace("i", DOTLESS) for sample in PRAGMAS),
    *(sample + " ü" for sample in (*PRAGMAS, *SPECIFIC_IGNORES)),
    "\n".join((*PRAGMAS, *VIOLATIONS, *NAMES, *ALLOWED_TEXTS)),
    " ".join(NAMES) + " " + NAMES[0] + "7 " + NAMES[0],
    "",
)
"""Every sample of the tests above, alone, in upper case, outside ASCII and all in one text."""


@pytest.mark.parametrize("code", [True, False])
def test_the_marks_change_no_finding(code: bool) -> None:
    """The scan asks a text for the marks of a pattern before it runs the pattern, and for one digest per candidate
    before it reads the tokens. Both only leave out work that finds nothing: on every sample, and on some files of
    this directory as the scan reads them, the findings are those of `reference_findings`, which does neither."""
    for sample in SAMPLES:
        assert sorted(text_findings(sample, code=code)) == sorted(reference_findings(sample, code=code)), sample
    assert any(reference_findings(sample, code=code) for sample in SAMPLES)
    for path in sorted(Path(__file__).parent.glob("*.py"))[:12]:
        text = path.read_text(encoding="utf-8")
        assert text_findings(text, code=code) == reference_findings(text, code=code) == [], path.name


def test_every_pattern_with_marks_has_a_sample_that_needs_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: without any one mark, a sample of the pattern is no longer found, so the test above sees a mark
    that is missing. Every mark is needed by a sample, and every sample of a pattern holds one."""
    module = globals()
    token_marks, pragma_marks = TOKEN_MARKS, PRAGMA_MARKS
    for mark in token_marks:
        needing = [sample for sample in TOKENS if mark in sample]
        assert needing, mark
        monkeypatch.setitem(module, "TOKEN_MARKS", tuple(other for other in token_marks if other != mark))
        assert all(text_findings(sample, code=False) == [] for sample in needing), mark
        assert all(reference_findings(sample, code=False) for sample in needing), mark
        monkeypatch.undo()
    assert all(any(mark in sample for mark in token_marks) for sample in TOKENS)
    for parts in pragma_marks:
        needing = [sample for sample in PRAGMAS if all(part in sample.lower() for part in parts)]
        assert needing, parts
        monkeypatch.setitem(module, "PRAGMA_MARKS", tuple(other for other in pragma_marks if other != parts))
        lost = [sample for sample in needing if text_findings(sample, code=True) == []]
        assert lost, parts
        assert all(reference_findings(sample, code=True) for sample in lost), parts
        monkeypatch.undo()
    assert all(any(all(part in sample.lower() for part in parts) for parts in pragma_marks) for sample in PRAGMAS)
    host = VIOLATIONS[0]
    monkeypatch.setitem(module, "LOCAL_HOST_MARK", "no such text")
    assert text_findings(host, code=False) == []
    assert reference_findings(host, code=False)
    monkeypatch.undo()
    never = re.compile("(?!)")
    marked = {"IPV4_MARK": IPV4_VIOLATIONS, "IPV6_MARK": IPV6_VIOLATIONS, "IPV6_INTERNAL_MARK": IPV6_VIOLATIONS}
    for mark, samples in marked.items():
        monkeypatch.setitem(module, mark, never)
        assert all(text_findings(sample, code=False) == [] for sample in samples), mark
        assert all(reference_findings(sample, code=False) for sample in samples), mark
        monkeypatch.undo()


TRICKY_WORDS = (
    chr(0x130) + "stanbul and " + chr(0x212A) + "9 and a" + chr(0x17F) + "b",
    "ü7é8 naïve\tfaçade\x0b\x0c\x1f\x7f\xa0end",
    "A_b-C.d/e:f\r\ng0h" + chr(0x660) + chr(0xFF11) + "i" + chr(0x1F600) + "j",
    "x" + chr(0xD800) + "y" + chr(0) + "z",
)
"""Texts whose lower case differs outside ASCII (a capital I with a dot, the Kelvin sign, a long s), digits and
blanks outside ASCII, control characters and a lone surrogate: `_words` reads them as the pattern does."""


def test_the_words_are_those_of_the_pattern() -> None:
    """`_words` returns what the scan read before: every match of `[a-z0-9]+` in the lower-cased text, in order."""
    texts = [*SAMPLES, *TRICKY_WORDS, "".join(chr(point) for point in range(0x3000))]
    texts += [path.read_text(encoding="utf-8") for path in sorted(Path(__file__).parent.glob("*.py"))[:12]]
    for text in texts:
        assert [word.decode() for word in _words(text)] == re.findall(r"[a-z0-9]+", text.lower()), text[:40]


def test_the_memory_of_no_names_holds_the_stripped_candidates() -> None:
    """`name_findings` does not strip the digits of a token it remembers as no name, because the memory holds the
    stripped form as well. So a name with digits behind it is found after its text without the name was read."""
    name = NAMES[1].rstrip("0123456789")
    assert name_findings("some words7 before 12 and after3x 45") == []
    assert name_findings(name[:-1] + " 77 " + name[1:] + "8") == []
    assert _NO_NAMES
    assert all(token.rstrip(_DIGITS) in _NO_NAMES for token in _NO_NAMES)
    assert len(name_findings("some words7 before " + name + "77 and after3x")) == len(
        reference_findings("some words7 before " + name + "77 and after3x", code=False)
    )
    assert name_findings("some words7 before " + name + "77 and after3x")


def test_scan_reports_and_skips(tmp_path: Path) -> None:
    (tmp_path / "docs" / "platform").mkdir(parents=True)
    (tmp_path / "docs" / "platform" / "a.md").write_text("see " + "10" + DOT + "0.0.1\n")
    (tmp_path / "docs" / "platform" / "b.bin").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "docs" / "platform" / "c.png").write_text("10" + DOT + "0.0.1")
    (tmp_path / "docs" / "platform" / "node_modules").mkdir()
    (tmp_path / "docs" / "platform" / "node_modules" / "d.md").write_text("10" + DOT + "0.0.1")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "test.yml").write_text("# " + _COVER + ": no cover\n")
    (tmp_path / ".github" / "workflows" / "platform-x.yml").write_text("# " + _COVER + ": no cover\n")
    (tmp_path / "Makefile").write_text("all:\n")
    assert scan(tmp_path) == [
        "docs/platform/a.md: IP address 10" + DOT + "0.0.1",
        ".github/workflows/platform-x.yml: coverage or lint exclusion: # " + _COVER + ": no cover",
    ]
