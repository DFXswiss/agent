"""The committed workflows, and the scripts the control workflows run, keep the rule and the pins of
`tests/platform/test_ci_start_rule.py`, checked in the light checks of every pull request.

That file takes over 20 s, so it runs in the heavy run `repository/ci rules` alone. Its pins of the scripts turned that
run red on develop several times (#3684, #3760, #3782 and #3825): each changed a pinned script without its pin, and no
light check read the pins; a date in the text of an ADR did the same. The checks of the committed files that broke
stand here, so such a pull request fails before its merge; what the rule refuses in changed workflows is tested
there."""

from __future__ import annotations

import re

from tests.platform import test_ci_start_rule as rule

DATE = re.compile(
    r"\b20\d{2}-\d{2}-\d{2}\b|\b\d{1,2} (?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\b"
)


def test_the_committed_workflows_keep_the_rule() -> None:
    """The structure of every workflow, and the pins of the control workflows, of the scripts they run and of the gate's
    script. A finding names the new pin: renew it there, in the same pull request."""
    assert rule.violations(rule.committed()) == []


def test_the_stable_control_files_are_pinned_whole() -> None:
    assert rule.file_pin_breaches(rule.committed_texts()) == []


def test_a_change_of_any_pinned_script_is_found() -> None:
    """Every script of `CONTROL_SCRIPTS`, also one that only another script names."""
    changed = rule.violations(rule.committed(), lambda path: rule.read_script(path) + b"\n")
    found = {path for path in rule.CONTROL_SCRIPTS if any(f"control script {path} changed" in line for line in changed)}
    assert found == set(rule.CONTROL_SCRIPTS)


def test_the_new_workflows_and_the_adr_body_carry_no_decision_date() -> None:
    """Only the status line of an ADR records its date (the repository's rule); no added workflow or ADR text does."""
    texts = {}
    for adr_name in ("902-no-ci-before-review-1.md", rule.ADR_957):
        adr = (rule.ROOT / "docs/platform/adr" / adr_name).read_text(encoding="utf-8").splitlines()
        texts[f"{adr_name} body"] = "\n".join(line for line in adr if not line.startswith("Status:"))
    for path in [rule.WORKFLOWS / rule.GATE_FILE, *sorted(rule.WORKFLOWS / name for name in rule.CANCELLERS)]:
        texts[path.name] = path.read_text(encoding="utf-8")
    for name in ("platform-static.yml", "platform-pr-check.yml", "platform-release-source.yml"):
        texts[name] = "\n".join(
            line
            for line in (rule.WORKFLOWS / name).read_text(encoding="utf-8").splitlines()
            if "ADR-902" in line or "Review 1" in line
        )
    assert {name: DATE.findall(text) for name, text in texts.items() if DATE.search(text)} == {}
