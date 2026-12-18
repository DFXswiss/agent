"""The platform browser under the hub's rule of direct GitHub access (ADR-1695, `workvm.github_rule`): a navigation to
a GitHub host never reaches the browser VM and answers `ok: false` with the refusal; a navigation elsewhere goes on;
without the rule nothing is checked; a malformed rule refuses the navigation as well. Against the kit of
`test_browser.py` (a migrated store, a fake Lima, a fake `workvm-browser` and a fake guest)."""

from __future__ import annotations

from typing import Any

from agent_hub.features import GITHUB_HUB_ONLY, Switches
from agent_hub.sessions import github_rule as hub_rule
from agent_runner.workvm import github_rule
from agent_runner.workvm.browser import Browsers

from .kit import World
from .test_browser import call, events, world  # noqa: F401 - `world` is the fixture of the browser kit

RULE = github_rule.of({"github_rule": hub_rule.rule(Switches("dev", frozenset({GITHUB_HUB_ONLY})))})


def ruled(rule: Any) -> Any:
    async def before(browsers: Browsers) -> None:
        browsers.workvms.deps.github_rule = lambda: rule

    return before


def test_a_navigation_to_github_never_reaches_the_browser_vm(world: World) -> None:  # noqa: F811
    url = "https://github.com/example-org/example-repo/pull/1"
    answer = call(world, "browser_navigate", {"url": url}, before=ruled(RULE))
    assert (answer["ok"], answer["error"]) == (False, github_rule.url_refusal(url, RULE))
    assert answer["url"] != url
    assert not [request for request in world.browser.requests if request[1]["tool"] == "browser_navigate"]
    action = events(world, "browser.action")[-1]
    assert (action["tool"], action["ok"]) == ("browser_navigate", False)


def test_a_navigation_elsewhere_goes_on(world: World) -> None:  # noqa: F811
    answer = call(world, "browser_navigate", {"url": "https://example.org/"}, before=ruled(RULE))
    assert answer["ok"] is True
    assert world.browser.requests[-1][1] == {"tool": "browser_navigate", "arguments": {"url": "https://example.org/"}}


def test_without_the_rule_a_navigation_to_github_goes_on(world: World) -> None:  # noqa: F811
    answer = call(world, "browser_navigate", {"url": "https://github.com/"}, before=ruled(None))
    assert answer["ok"] is True


def test_a_malformed_rule_refuses_the_navigation(world: World) -> None:  # noqa: F811
    def malformed() -> github_rule.Rule | None:
        return github_rule.of({"github_rule": {"hosts": "github.com"}})

    async def before(browsers: Browsers) -> None:
        browsers.workvms.deps.github_rule = malformed

    answer = call(world, "browser_navigate", {"url": "https://example.org/"}, before=before)
    assert (answer["ok"], answer["error"]) == (False, github_rule.MISSING)
    assert not [request for request in world.browser.requests if request[1]["tool"] == "browser_navigate"]


def test_other_tools_are_not_judged_by_their_url(world: World) -> None:  # noqa: F811
    """Only a navigation names where the browser goes; a snapshot of the open page is no access of its own."""
    assert call(world, "browser_snapshot", {}, before=ruled(RULE))["ok"] is True
