"""Parity of the hub's copy of the pull request text rule (`agent_hub.automerge.rules.text` and `.pull_text`, ADR-1316
P5) with the device's originals (`agent_runner.github.text_rules`, `agent_runner.github.pull_text` and
`agent_cli.readme_only`), as ADR-1137 section 5 does for `pulls.a38_reviews`.

`text_corpus.json` holds every distinct call the device's own tests make of the rules a pull request's title and text
are judged by (`test_text_rules.py`, `test_pull_text_rule.py`, `test_pull_text_lines.py`, `test_text_gate.py`,
`test_automerge.py`, `test_watch.py`): each `CONTRIBUTING.md` text, title, body, rule and file list they judge, recorded
from those tests as they ran (calls of more than 6,000 characters left out). Both implementations get each call and
must give the same answer - every refusal code with its sentence. The facts the device reads at GitHub are compared
with a client double that answers what the hub reads itself."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import readme_only
from agent_cli.a38_review import looks_like_review
from agent_hub.automerge.rules import pull_text, text
from agent_runner.github import pull_text as device_pull_text
from agent_runner.github import text_rules
from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache
from tests.platform.runner.github.run10_kit import NoGit

CORPUS = Path(__file__).with_name("text_corpus.json")
ENTRIES: list[dict[str, Any]] = json.loads(CORPUS.read_text("utf-8"))["entries"]
ROOT = Path(__file__).resolve().parents[5]


def as_device(value: Any) -> Any:
    """A recorded value for the original: a rule as `text_rules.Rule`, lists as they were."""
    if isinstance(value, dict) and "__rule__" in value:
        fields = value["__rule__"]
        return text_rules.Rule(**{**fields, "lines": tuple((name, tuple(names)) for name, names in fields["lines"])})
    if isinstance(value, dict):
        return {key: as_device(item) for key, item in value.items()}
    if isinstance(value, list):
        return [as_device(item) for item in value]
    return value


def as_hub(value: Any) -> Any:
    """A recorded value for the copy: a rule as `text.Rule`."""
    if isinstance(value, dict) and "__rule__" in value:
        fields = value["__rule__"]
        return text.Rule(**{**fields, "lines": tuple((name, tuple(names)) for name, names in fields["lines"])})
    if isinstance(value, dict):
        return {key: as_hub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [as_hub(item) for item in value]
    return value


def plain(value: Any) -> Any:
    """An answer in a form both implementations share: a rule or a refusal as its fields."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.astuple(value)
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, set):
        return sorted(value)
    return value


ORIGINALS: dict[str, tuple[Callable[..., Any], Callable[..., Any]]] = {
    "repo_rule": (text_rules.repo_rule, text.repo_rule),
    "lines_of": (text_rules.lines_of, text.lines_of),
    "pull_request": (text_rules.pull_request, text.pull_request),
    "summary": (text_rules.summary, text.summary),
    "required": (text_rules.required, text.required),
    "title_of": (text_rules.title_of, text.title_of),
    "pull_shape": (text_rules.pull_shape, text.pull_shape),
    "reports_review": (text_rules.reports_review, text.reports_review),
    "unanswered": (text_rules.unanswered, text.unanswered),
    "titled": (text_rules.titled, text.titled),
    "release_of": (device_pull_text.release_of, pull_text.release_of),
    "over_ceiling": (device_pull_text.over_ceiling, pull_text.over_ceiling),
    "github_is_markdown_only": (readme_only.github_is_markdown_only, pull_text.github_is_markdown_only),
}


def call(function: Callable[..., Any], entry: dict[str, Any], convert: Callable[[Any], Any]) -> Any:
    args = convert(entry["args"])
    if entry["function"] == "unanswered" and len(args) > 2 and args[2] is not None:
        args[2] = dict(args[2])
    return function(*args, **convert(entry["kwargs"]))


def test_the_corpus_holds_every_rule_the_device_tests_judge() -> None:
    """The corpus reaches every function compared (a re-recording that lost one would fail here)."""
    assert {entry["function"] for entry in ENTRIES} == set(ORIGINALS)
    assert len(ENTRIES) > 1000


@pytest.mark.parametrize("name", sorted(ORIGINALS))
def test_every_recorded_call_has_the_same_answer(name: str) -> None:
    device, hub = ORIGINALS[name]
    for entry in (entry for entry in ENTRIES if entry["function"] == name):
        assert plain(call(hub, entry, as_hub)) == plain(call(device, entry, as_device)), entry


REVIEW_LINES = [
    "Review 1 (model A (b) and Review 2 (c): no defects",
    "Review 1: approved, Review 2: approved",
    "Review 1 and 2 and 2 / 1: no defects",
    "Reviews 1 & 2 (x) + 1: passed",
    "Review 1 (open aside: 3 findings",
    "Erster Review ergab keine Mängel; zweiter Review hat 2 Befunde",
    "+, and  (x)+Review 1, Review 1",  # a run of the chain decided twice (`_rest`)
]
CODE_BODIES = [
    "EN:\nSummary with ``double `tick` code`` and `single`.\n\n## Depends on\n\n- Merge order: ``a ` b``\n",
    "EN:\nOne.\n\n## Production impact\n\n- Running processes: `<details>`\n- Data changes: ``<p>`` and `x`\n",
    "EN:\nA ``` b `` c ` d ```` e.\n",
    "EN:\nOpen ``` run without close and `` pair ``.\n",
]


def test_the_branches_the_device_tests_reach_only_with_long_texts_agree() -> None:
    """Texts the device reaches in its tests of linear time only (code spans of several backticks, a chain of review
    runs with asides, a review marker in a title), and a line that is no required line, judged by both."""
    rule = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    hub_rule = as_hub({"__rule__": dataclasses.asdict(rule)})
    for line in REVIEW_LINES:
        assert text.reports_review(line) == text_rules.reports_review(line), line
    for body in CODE_BODIES:
        for markdown_only in (False, True):
            assert plain(text.required(body, hub_rule, markdown_only=markdown_only)) == plain(
                text_rules.required(body, rule, markdown_only=markdown_only)
            ), body
        assert plain(text.summary(body, hub_rule, pull=True)) == plain(text_rules.summary(body, rule, pull=True))
        assert text.without_code(body, inline=False, escaped=True) == text_rules.without_code(
            body, inline=False, escaped=True
        )
    for title in ("01a27446 - <!-- A38-REVIEW:v1 -->", "01a27446 - First review with Model A"):
        assert plain(text.pull_request(title, "EN:\nOne.", hub_rule, markdown_only=False, release=False)) == plain(
            text_rules.pull_request(title, "EN:\nOne.", rule, markdown_only=False, release=False)
        )
    pattern = text._name_pattern("Merge order")
    for lines in (["plain text"], ["- Other: x"], ["- Merge order: x"], ["- Merge order:", "  - sub"]):
        assert text._answer_at(lines, 0, pattern) == text_rules._answer_at(
            lines, 0, text_rules._name_pattern("Merge order")
        )


PAGE = "https://agent.example.org/github/DFXswiss/agent/pull/2279"
PAGE_BODIES = [
    f"{PAGE}\n\nEN:\nOne.",
    f"{PAGE}\r\n\r\nEN:\r\nOne.",
    f"{PAGE}\nEN:\nOne.",
    f"{PAGE} \n\nEN:\nOne sentence.\nTwo sentences.",
    PAGE,
    f"{PAGE}\n",
    f"{PAGE}\n{PAGE}\n\nEN:\nOne.",
    f"EN:\n{PAGE}",
    f"x {PAGE}\n\nEN:\nOne.",
    f"{PAGE}0x\n\nEN:\nOne.",
    "http://localhost:8788/github/o/r/pull/1\n\nEN:\nOne.",
    "https://agent.example.org/github/o/r/pull/0\n\nEN:\nOne.",
    "https://agent.example.org/github/o/pull/1\n\nEN:\nOne.",
    f"{PAGE}\n\nEN:\nOne.\n\n## Production impact\n\n- Running processes: none - no process changes here at all.\n",
]
"""Pull request texts with and without the page line first (PR-2279, ADR-702 amendment of 2026-12-23)."""


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("body", PAGE_BODIES)
def test_the_page_line_is_judged_alike_by_both_copies(body: str, on: bool) -> None:
    """Both copies skip exactly the same first line while the switch is on (`page_line`), none while it is off, and
    judge the rest alike: summary, sections and the whole text."""
    rule = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    hub_rule = as_hub({"__rule__": dataclasses.asdict(rule)})
    assert text.unlinked(body) == text_rules.unlinked(body)
    assert text.PAGE_LINE.pattern == text_rules.PAGE_LINE.pattern
    for found_rule, hub_found in ((rule, hub_rule), (text_rules.TEAM, text.TEAM)):
        assert plain(text.summary(body, hub_found, pull=True, page_line=on)) == plain(
            text_rules.summary(body, found_rule, pull=True, page_line=on)
        )
        assert plain(text.summary(body, hub_found, page_line=on)) == plain(
            text_rules.summary(body, found_rule, page_line=on)
        )
        for markdown_only in (False, True):
            assert plain(text.required(body, hub_found, markdown_only=markdown_only, page_line=on)) == plain(
                text_rules.required(body, found_rule, markdown_only=markdown_only, page_line=on)
            )
            assert plain(
                text.pull_request(TITLE, body, hub_found, markdown_only=markdown_only, release=False, page_line=on)
            ) == plain(
                text_rules.pull_request(
                    TITLE, body, found_rule, markdown_only=markdown_only, release=False, page_line=on
                )
            )


@pytest.mark.parametrize("judged", [text_rules.pull_request, "hub"])
def test_the_page_line_stands_before_the_summary_and_counts_for_no_limit_only_while_the_switch_is_on(
    judged: Any,
) -> None:
    """The amended rule (CONTRIBUTING.md "Pull request text"), in both copies: with the switch on (`page_line`) a text
    with the line first keeps the rule exactly as it keeps it without; any other first line, or the line further
    down, is judged as before; with the switch off - also the default, a state not known - the line is judged like any
    other line, as before the change."""
    found = as_hub_call if judged == "hub" else judged
    rule = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "CONTRIBUTING.md")
    assert rule is not None

    def codes(body: str, **on: bool) -> set[str]:
        return {item[0] for item in plain(found(TITLE, body, rule, markdown_only=False, release=False, **on))}

    # both summary blocks, which this repository's rule requires (ADR-702, amendment of 2026-12-26)
    whole = GOOD.replace("\n\n## Production", "\n\n**DE:** Der Hub lehnt solche Texte ab.\n\n## Production", 1)
    assert codes(whole) == codes(whole, page_line=True) == set()
    assert codes(f"{PAGE}\n\n{whole}", page_line=True) == set()
    assert codes(f"{PAGE}\r\n{whole}", page_line=True) == set()
    longer = whole.replace("EN:\n", "EN:\nOne.\nTwo.\nThree.\nFour.\n", 1)
    assert codes(f"{PAGE}\n\n{longer}", page_line=True) == {"summary_too_long"}
    assert "summary_labels" in codes(f"See {PAGE}\n\n{whole}", page_line=True)
    # the switch off: the line is the summary's first line, so the labels come too late, as before
    assert "summary_labels" in codes(f"{PAGE}\n\n{whole}")
    assert "summary_labels" in codes(f"{PAGE}\n\n{whole}", page_line=False)
    assert text_rules.unlinked(f"{PAGE}\nrest") == "rest"
    assert text_rules.unlinked(f"rest\n{PAGE}") == f"rest\n{PAGE}"
    assert text_rules.unlinked("") == ""


def as_hub_call(title: str, body: str, rule: Any, **kwargs: Any) -> list[Any]:
    """`text.pull_request` with the device's rule turned into the hub's."""
    return text.pull_request(title, body, as_hub({"__rule__": dataclasses.asdict(rule)}), **kwargs)


def test_the_codes_the_message_and_the_constants_agree() -> None:
    assert text.CODES == text_rules.CODES
    for name in ("MESSAGE_LIMIT", "SECTION_LIMIT", "LABEL_LIMIT", "NONE_REASON", "MANY_FILES", "EN", "DE"):
        assert getattr(text, name) == getattr(text_rules, name), name
    assert dataclasses.astuple(text.TEAM) == dataclasses.astuple(text_rules.TEAM)
    assert (text.BEGIN_MARK, text.END_MARK) == ("<!-- DFX-LOCAL-CI:v1 -->", "<!-- /DFX-LOCAL-CI:v1 -->")
    for body in (None, "", "A38-REVIEW:v1", "<!-- A38-REVIEW:v1 -->", "review"):
        assert text.looks_like_review(body) == looks_like_review(body), body
    for code in text.CODES:
        broken = [text.Broken(code, f"Rule {code} broke."), text.Broken("summary_missing", "é" * 2000)]
        device = [text_rules.Broken(item.code, item.text) for item in broken]
        assert text.message(broken) == text_rules.message(device)
        assert pull_text.merge_message(broken) == device_pull_text.merge_message(device)
    assert pull_text.MERGE_LEAD == device_pull_text.MERGE_LEAD
    assert (pull_text.CONTRIBUTING, pull_text.RELEASE_PAIRS) == (
        device_pull_text.CONTRIBUTING,
        device_pull_text.RELEASE_PAIRS,
    )
    assert (pull_text.COMPARE_FILES, pull_text.CEILING, pull_text.FILE_PAGES, pull_text.NO_FILE) == (
        device_pull_text.COMPARE_FILES,
        device_pull_text.CEILING,
        device_pull_text.FILE_PAGES,
        device_pull_text.NO_FILE,
    )


class Client(NoGit):
    """A GitHub client double for the device's reads: `files` the pages of a file list (None: more pages than the cap,
    GitHub's cut), `compare` the answer of the compare, `contributing` the text of `CONTRIBUTING.md` (None: none)."""

    def __init__(self, *, files: list[Any] | None = None, compare: Any = None, contributing: str | None = None) -> None:
        self.files, self.compare, self.contributing = files, compare, contributing
        self.cache_key, self.cache = "parity", ResponseCache()  # what the device keeps of missing files (`absent`)

    async def items(self, path: str, *, max_pages: int) -> list[Any]:
        if self.files is None:
            raise GitHubError("invalid_response")
        return self.files

    async def request(self, method: str, path: str, params: Any = None) -> Any:
        if "/compare/" in path:
            return SimpleNamespace(data=self.compare)
        if self.contributing is not None and path.endswith("/contents/.github"):  # its listing names the file
            return SimpleNamespace(data=[{"name": "CONTRIBUTING.md", "type": "file"}])
        if self.contributing is None or not path.endswith("/.github/CONTRIBUTING.md"):
            raise GitHubError("not_found", status=404)
        return SimpleNamespace(data={"content": base64.b64encode(self.contributing.encode()).decode()})


def entry(name: str, status: Any = "modified", **extra: Any) -> dict[str, Any]:
    return {"filename": name, "status": status, **extra}


FILE_LISTS: list[list[Any]] = [
    [],
    [entry("README.md")],
    [entry("docs/a.md"), entry("b.md", "added"), entry("c.md", "removed"), entry("d.md", "changed")],
    [entry("a.md"), entry("src/x.py")],
    [entry("new.md", "renamed", previous_filename="old.md")],
    [entry("new.md", "renamed", previous_filename="old.py")],
    [entry("new.md", "copied", previous_filename="")],
    [entry("new.md", "renamed")],
    [entry("a.md", "unchanged")],
    [entry("a.md", 7)],
    [{"status": "added"}],
    [entry("", "added")],
    ["not an entry"],
    [entry(f"f{index}.md") for index in range(501)],
]


def outcome(read: Callable[[], Any]) -> Any:
    """The answer of a read, or `failed` when it fails as the device's does (`invalid_response`, the hub's
    `Invalid`)."""
    try:
        return read()
    except (GitHubError, pull_text.Invalid):
        return "failed"


def test_markdown_only_agrees_with_the_device_read() -> None:
    """`markdown_only` and `compared` on what the hub read give the device's answer on what it read; a read the device
    fails (an entry or a compare that is no object) fails at the hub too."""
    for files in FILE_LISTS:
        for changed in (len(files), len(files) + 1, 0, 500, True, "3", None):
            client = Client(files=files)
            device = outcome(lambda: asyncio.run(device_pull_text.markdown_only(client, "o/r", 1, changed)))  # type: ignore[arg-type]  # noqa: B023
            assert outcome(lambda: pull_text.markdown_only(files, changed)) == device, (files[:3], changed)  # noqa: B023
        client = Client(compare={"files": files})
        device = outcome(lambda: asyncio.run(device_pull_text.compared(client, "o/r", "main", "f")))  # type: ignore[arg-type]  # noqa: B023
        assert outcome(lambda: pull_text.compared({"files": files})) == device, files[:3]  # noqa: B023
    answers: list[Any] = [None, {}, {"files": "x"}, [], {"files": [entry("a.md")] * 300}]
    for answer in answers:
        client = Client(compare=answer)
        device = outcome(lambda: asyncio.run(device_pull_text.compared(client, "o/r", "main", "f")))  # type: ignore[arg-type]  # noqa: B023
        assert outcome(lambda: pull_text.compared(answer)) == device, answer  # noqa: B023
    # a list cut at the page cap: GitHub's answer the device reads as cut, the hub's `None`
    device = asyncio.run(device_pull_text.markdown_only(Client(files=None), "o/r", 1, 3))  # type: ignore[arg-type]
    assert pull_text.markdown_only(None, 3) is device is False
    for files in FILE_LISTS:
        for truncated in (False, True):
            assert pull_text.github_is_markdown_only(files, truncated=truncated) == readme_only.github_is_markdown_only(
                files, truncated=truncated
            )
            assert pull_text.github_file_paths(files) == readme_only.github_file_paths(files)


CONTRIBUTING_TEXTS: list[str | None] = [
    None,
    "No rule here.",
    (ROOT / "CONTRIBUTING.md").read_text("utf-8"),
    "Visible summary: at most one sentence of English, labeled `EN:` / `DE:` on their own lines.\n",
    "Visible summary: at most four sentences of English, then at most four sentences of German, labeled `EN:` / `DE:`"
    " on their own lines.\nRequired summary: both `EN:` and `DE:`, in every pull request.\n",
]


def test_the_rule_of_a_base_agrees_with_the_device_read() -> None:
    for contributing in CONTRIBUTING_TEXTS:
        for ref in (None, "develop"):
            client = Client(contributing=contributing)
            device_rule, device_digest = asyncio.run(device_pull_text.rule_with_digest(client, "o/r", ref))  # type: ignore[arg-type]
            found = None if contributing is None else (contributing, ".github/CONTRIBUTING.md")
            rule, digest = pull_text.rule_with_digest(found, "o/r", ref)
            assert (dataclasses.astuple(rule), digest) == (dataclasses.astuple(device_rule), device_digest)
            if contributing is not None:
                assert digest == hashlib.sha256(f".github/CONTRIBUTING.md\n{contributing}".encode()).hexdigest()
            assert (rule is text.TEAM) == (device_rule is text_rules.TEAM)


TITLE = "01a27446 - Hub refuses pull request texts that break the rule"
GOOD = (
    "EN:\nThe hub refuses texts that break the rule.\n\n## Production impact\n\n"
    "- Running processes: none - no process changes here at all.\n"
    "- Customers and partners: none - nobody notices any change.\n"
    "- Data changes: none - no table or row changes.\n"
    "- Deploy concerns: none - any order of hub and runners works.\n"
    "- Who has to act after the merge: nobody - no manual step.\n\n## Depends on\n\n"
    "- Companion PRs: none - this change ships alone.\n"
    "- PRs touching the same files or functions: none - no open change touches them.\n- Merge order: any.\n"
)
PULLS: list[dict[str, Any]] = [
    {"title": TITLE, "body": GOOD, "changed_files": 3},
    {"title": "no prefix", "body": GOOD, "changed_files": 3},
    {"title": TITLE, "body": "EN:\nOnly a summary.", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nDocs.\n\nProduction impact: none - docs only", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nReview 1: no defects.\n\nDE:\nEins.\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nReview 1: no defects.\n\nDE:\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\n\nDE:\nEins.\n", "changed_files": 1},
    {"title": TITLE, "body": "Early.\n\nEN:\nOne.\n\nDE:\n", "changed_files": 1},
    {"title": TITLE, "body": "DE:\n\nEN:\nOne.\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n<span></span>&nbsp;\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n`---`\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n- [ ] TODO\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n[![](a.png)](https://example.com)\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n- [Eins](https://example.com)\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n>> TODO\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n[](https://example.com/a(b(c)))\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n[](Zwei Wörter.)\n", "changed_files": 1},
    {"title": TITLE, "body": 'EN:\nOne.\n\nDE:\n[](<a b> "A title")\n', "changed_files": 1},
    {"title": TITLE, "body": 'EN:\nOne.\n\nDE:\n[](a "say \\"Hi\\"")\n', "changed_files": 1},
    {"title": TITLE, "body": 'EN:\nOne.\n\nDE:\n[<span title="]"></span>](b)\n', "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n\\[](Wort)\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n](<>)\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n](<https://example.com>)\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n`[](Wort)`\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n```\n[](a(b(c)))\n```\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n```\n\n```\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n~~~text\nEins <br>\n~~~\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n\n    ---\n", "changed_files": 1},
    {"title": TITLE, "body": "DE:\nEins.\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\nEins.\n</details>\n", "changed_files": 1},
    {"title": TITLE, "body": "<summary>A.</summary>\nEN:\nOne.\n\nDE:\nEins.\n<details>\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n\n</details>\nEins.\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n```\n```\n<details>\n", "changed_files": 1},
    {"title": TITLE, "body": "<details>\nA.\n</details>\nEN:\nOne.\n\nDE:\nEins.\n<details>\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n<details>\n", "changed_files": 1},
    {"title": TITLE, "body": "EN:\nOne.\n\nDE:\n<details>\nText.\n</details>\nA footer.\n", "changed_files": 1},
    {"title": 5, "body": None, "changed_files": 600},
    {
        "title": "Release",
        "body": "",
        "changed_files": 2,
        "head": {"ref": "develop", "repo": {"full_name": "O/R"}},
        "base": {"ref": "staging"},
        "user": {"type": "Bot"},
    },
    {"head": {"ref": "staging", "repo": {"full_name": "x/y"}}, "base": {"ref": "main"}, "user": {"type": "Bot"}},
    {"head": "x", "base": None, "user": "bot"},
]


@pytest.mark.parametrize("contributing", CONTRIBUTING_TEXTS)
def test_an_existing_pull_request_is_judged_as_the_device_judges_it(contributing: str | None) -> None:
    found = None if contributing is None else (contributing, "CONTRIBUTING.md")
    rule, _digest = pull_text.rule_with_digest(found, "o/r", "develop")
    device_rule = as_device({"__rule__": dataclasses.asdict(rule)}) if rule is not text.TEAM else text_rules.TEAM
    for pull in PULLS:
        for files in ([entry("a.md")], [entry("a.py")]):
            client = Client(files=files)
            device = asyncio.run(device_pull_text.facts_of(client, "o/r", 1, pull, rule=device_rule))  # type: ignore[arg-type]
            facts = pull_text.facts_of(
                pull, "o/r", rule, files if pull_text.needs_files(rule, facts_release(pull)) else None
            )
            assert (facts.markdown_only, facts.release, facts.many) == (
                device.markdown_only,
                device.release,
                device.many,
            )
            assert pull_text.written(facts) == device_pull_text.written(device)
            assert plain(pull_text.judged(pull, facts)) == plain(device_pull_text.judged(pull, device)), (pull, files)


def facts_release(pull: dict[str, Any]) -> bool:
    return pull_text.release_of(pull, "o/r")
