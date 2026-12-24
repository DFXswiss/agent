"""ADR-1191: the device hint `events` only for an event the device's pull can return (`agent_hub.events.device_kinds`).

The hub hints a device (`agent_hub.events.store.hint_devices`, sent by `agent_hub.events.notify`) only for a kind that
`GET /v1/device/pull` in the runner's form (cursors, no `kinds`) returns of the event's scope. Every expectation here
is derived from the pull's own answer (`agent_hub.device.pull.allowed_kinds`) and the kind matrix, so a kind added to
either side, or a kind the pull stops returning, moves the hint with it.

`figures` counts, for a mix of event kinds, the hints the hub sends and the pulls they cause that find nothing new,
before this change and after it. The mix is a parameter: `AGENT_DEVICE_HINT_MIX` (a JSON object
`{"<scope>:<kind>": <events>}`) and `AGENT_DEVICE_HINT_READERS` (reading devices per scope besides the author) replace
the illustrative default, so a measured production mix can be plugged in:

    AGENT_DEVICE_HINT_MIX='{"wg:session.output": 6000, ...}' python3 -m tests.platform.hub.events.test_device_hint_kinds
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping

from agent_hub.device import pull
from agent_hub.events import device_kinds, watched
from agent_hub.log.events import KIND_RULES

RULE_KINDS = frozenset((rule.scope, rule.kind) for rule in KIND_RULES)
"""Every `(scope, kind)` of the kind matrix (04-crypto.md section 4.3)."""
CI_CHECK = "ci.check"

DEFAULT_READERS = 2
"""Reading devices per scope besides the author in the illustrative mix (the events scene has two)."""
DEFAULT_MIX: Mapping[str, int] = {
    # illustrative, not measured: one busy hour of one workgroup and its organization
    "wg:session.output": 6000,
    "wg:session.tool": 3000,
    "wg:session.hook": 1500,
    "wg:session.status": 600,
    "wg:session.error": 20,
    "wg:operation.params": 300,
    "wg:operation.result": 300,
    "wg:platform.read": 400,
    "wg:prompt": 80,
    "wg:task.meta": 60,
    "wg:task.fields": 120,
    "wg:task.agent_name": 10,
    "wg:task.worklog": 20,
    "wg:task.todo": 30,
    "wg:ci.check": 900,
    "wg:browser.action": 500,
    "wg:browser.state": 50,
    "wg:workvm.run": 100,
    "wg:workvm.state": 60,
    "wg:test.run": 40,
    "wg:support.info": 5,
    "wg:milestone.profile": 5,
    "wg:milestone.item": 20,
    "wg:settings.workgroup": 2,
    "wg:whiteboard.entry": 30,
    "org:org.profile": 1,
    "org:member.profile": 2,
    "org:member.name": 3,
    "org:topic.profile": 5,
    "org:label.profile": 5,
    "org:view.profile": 10,
    "org:rules.org": 1,
    "org:milestone.item": 10,
    "org:whiteboard.entry": 5,
}


def hinted_before(scope: str, kind: str) -> bool:
    """The rule before this change, kept only to count the figures: every kind but the watched ones and `ci.check`."""
    del scope
    return kind not in watched.KINDS and kind != CI_CHECK


def returned(scope: str, kind: str) -> bool:
    """The device's pull in the runner's form returns an event of this kind of such a scope."""
    return kind in pull.allowed_kinds(scope, None)


def parse_mix(text: str) -> dict[tuple[str, str], int]:
    """`{"<scope>:<kind>": <events>}` as `{(scope, kind): events}`; a pair outside the kind matrix is an error."""
    found: dict[tuple[str, str], int] = {}
    for key, count in json.loads(text).items():
        scope, _, kind = key.partition(":")
        if (scope, kind) not in RULE_KINDS or not isinstance(count, int) or count < 0:
            raise ValueError(f"not a kind of the matrix with a count: {key}")
        found[(scope, kind)] = count
    return found


def figures(mix: Mapping[tuple[str, str], int], readers: int) -> dict[str, int]:
    """Hints sent and pulls that find nothing new, before and after, for `mix` with `readers` devices per scope.

    Every hint makes the device pull at once (`agent_runner.inbox.pull.Inbox.loop`); a hint for an event its pull never
    returns makes a pull that finds nothing new. Coalescing of hints that arrive while a pull runs is left out, so the
    counts are the upper bound of the pulls they cause."""
    counts = {"events": 0, "hints_before": 0, "empty_before": 0, "hints_after": 0, "empty_after": 0, "lost": 0}
    for (scope, kind), events in mix.items():
        counts["events"] += events
        before = events * readers if hinted_before(scope, kind) else 0
        after = events * readers if device_kinds.pulled(scope, kind) else 0
        useful = events * readers if returned(scope, kind) else 0
        counts["hints_before"] += before
        counts["hints_after"] += after
        counts["empty_before"] += before - min(before, useful)
        counts["empty_after"] += after - min(after, useful)
        counts["lost"] += min(before, useful) - min(after, useful)
    return counts


def test_the_hint_follows_the_pull_for_every_kind_of_both_scopes() -> None:
    """Every kind the pull never returns gets no hint, every kind it returns still does - org and workgroup scope."""
    assert {scope for scope, _kind in RULE_KINDS} == {"org", "wg"}
    for scope, kind in sorted(RULE_KINDS):
        assert device_kinds.pulled(scope, kind) is returned(scope, kind), (scope, kind)
    never = {(scope, kind) for scope, kind in RULE_KINDS if not returned(scope, kind)}
    assert {("wg", "support.info"), ("wg", "task.fields"), ("wg", "milestone.item"), ("org", "member.name")} <= never
    assert {("wg", CI_CHECK), ("wg", "browser.action")} <= never
    assert all(device_kinds.pulled("org", kind) for kind in pull.ORG_KINDS)


def test_the_pull_reads_the_one_definition() -> None:
    assert pull.WG_KINDS is device_kinds.WG_KINDS
    assert pull.ORG_KINDS is device_kinds.ORG_KINDS
    assert device_kinds.scope_kinds("org") is device_kinds.ORG_KINDS
    assert device_kinds.scope_kinds("wg") is device_kinds.WG_KINDS
    assert not device_kinds.WG_KINDS & watched.KINDS


def test_no_pullable_kind_loses_its_hint_and_no_hint_finds_nothing() -> None:
    """Before: a hint for every kind but the watched ones and `ci.check`; after: only for what the pull returns."""
    every = dict.fromkeys(RULE_KINDS, 1)
    counted = figures(every, 1)
    assert counted["lost"] == 0
    assert counted["empty_after"] == 0
    assert counted["hints_after"] == sum(1 for scope, kind in RULE_KINDS if returned(scope, kind))
    assert counted["empty_before"] == sum(
        1 for scope, kind in RULE_KINDS if hinted_before(scope, kind) and not returned(scope, kind)
    )
    assert counted["empty_before"] > 0


def test_the_figures_of_the_illustrative_mix() -> None:
    mix = parse_mix(json.dumps(DEFAULT_MIX))
    counted = figures(mix, DEFAULT_READERS)
    assert counted == {
        "events": 14194,
        "hints_before": 25588,
        "empty_before": 368,
        "hints_after": 25220,
        "empty_after": 0,
        "lost": 0,
    }


def test_a_mix_names_kinds_of_the_matrix() -> None:
    assert parse_mix('{"org:org.profile": 2}') == {("org", "org.profile"): 2}
    for text in ('{"org:session.output": 1}', '{"wg:nope": 1}', '{"wg:prompt": -1}', '{"wg:prompt": "1"}'):
        try:
            parse_mix(text)
        except ValueError:
            continue
        raise AssertionError(text)


def main() -> None:
    """Print the figures of the mix of the environment (module docstring), else of the illustrative one."""
    mix = parse_mix(os.environ.get("AGENT_DEVICE_HINT_MIX") or json.dumps(DEFAULT_MIX))
    readers = int(os.environ.get("AGENT_DEVICE_HINT_READERS") or DEFAULT_READERS)
    print(json.dumps({"readers": readers, **figures(mix, readers)}, sort_keys=True))


if __name__ == "__main__":
    main()
