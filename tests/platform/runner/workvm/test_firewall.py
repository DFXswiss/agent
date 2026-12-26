"""U-RUN-workvm firewall: pf anchor `com.apple/000.agent.workvm` render, watcher, check, install and uninstall
(13-work-vm.md 6.2, 6.3; KOR-29 operations finding 1).

`pfctl`, `launchctl` and file writes are injected; the live answers imitate pfctl's canonical rule output. The
watcher script is run for real by `/bin/sh` with stub commands in place of `warp-cli`, `route`, `pfctl` and `pkill`.
"""

from __future__ import annotations

import collections
import dataclasses
import fcntl
import ipaddress
import os
import plistlib
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from agent_runner import rlimits
from agent_runner.errors import RunnerError
from agent_runner.workvm import firewall
from agent_runner.workvm.firewall import InstallStep, Slot

SLOTS = [Slot(1, "agentwvm01", 602, 47201), Slot(0, "agentwvm00", 601, 47200)]
EGRESS = "utun4"


def rendered(egress: str | None = EGRESS) -> str:
    return firewall.render(SLOTS, egress, 500)


def live_rules(uid: int, port: int, egress: str | None = EGRESS) -> list[str]:
    rules = [
        f"pass out quick on lo0 inet proto tcp from 127.0.0.1 to 127.0.0.1 port = {port} user = {uid} flags S/SA"
        " keep state",
        f"pass out quick on lo0 inet proto tcp from 127.0.0.1 port = {port} to 127.0.0.1 user = {uid} no state",
        f"block return out quick on lo0 proto tcp all user = {uid}",
        f"block return out quick on lo0 proto udp all user = {uid}",
        f"block return out quick proto tcp from any to <workvm_blocked> user = {uid}",
        f"block return out quick proto udp from any to <workvm_blocked> user = {uid}",
        f"block return out quick proto tcp from any to any port = smtp user = {uid}",
    ]
    if egress:
        rules += [
            f"pass out quick on {egress} proto tcp all user = {uid} flags S/SA keep state (if-bound, max 4096,"
            " source-track rule, max-src-conn 2048, max-src-conn-rate 2000/10)",
            f"pass out quick on {egress} proto udp all user = {uid} keep state (if-bound, max 4096, source-track rule,"
            " max-src-conn 2048, max-src-conn-rate 2000/10)",
        ]
    return [*rules, f"block return out quick all user = {uid}"]


def live_guard(egress: str | None = EGRESS) -> str:
    """The unattributed guard as pfctl prints it (unoptimized)."""
    where = f"on ! {egress} " if egress else ""
    return (
        "block drop out quick proto tcp from any to <workvm_blocked> user = unknown flags S/SA\n"
        "block drop out quick proto udp from any to <workvm_blocked> user = unknown\n"
        f"block drop out quick {where}proto tcp all user = unknown flags S/SA\n"
        f"block drop out quick {where}proto udp all user = unknown\n"
    )


def live_slots(egress: str | None = EGRESS) -> str:
    """The slot rules alone as pfctl prints them: the anchor an installation before the guard loaded."""
    rules = [*live_rules(601, 47200, egress), *live_rules(602, 47201, egress)]
    return "\n".join(rules) + "\n"


def live_anchor(egress: str | None = EGRESS) -> str:
    return live_slots(egress) + live_guard(egress)


LIVE_ANCHOR = live_anchor()
LIVE_ENTRIES = [*firewall.BLOCKED_V4, *firewall.BLOCKED_V6]
LIVE_TABLE = "".join(f"   {e}\n" for e in LIVE_ENTRIES)
LIVE_MAIN = (
    'scrub-anchor "com.apple/*" all fragment reassemble\n'
    'anchor "com.apple/*" all\n'
    'anchor "com.cloudflare.warp_svc" all\n'
)
ANCHOR = "com.apple/000.agent.workvm"
LIVE_CHILDREN = f"  {ANCHOR}\n  com.apple/200.AirDrop\n  com.apple/250.ApplicationFirewall\n"
LIVE_INFO = "Status: Enabled for 0 days 01:02:03           Debug: Urgent\n"
LIVE_IFACES = "lo0\nen0\n"

Answers = dict[tuple[str, ...], tuple[int, str]]


def healthy() -> Answers:
    return {
        ("/sbin/pfctl", "-s", "info"): (0, LIVE_INFO),
        ("/sbin/pfctl", "-a", ANCHOR, "-sr"): (0, LIVE_ANCHOR),
        ("/sbin/pfctl", "-sr"): (0, LIVE_MAIN),
        ("/sbin/pfctl", "-s", "Interfaces", "-v"): (0, LIVE_IFACES),
        ("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show"): (0, LIVE_TABLE),
        ("/sbin/pfctl", "-a", "com.apple", "-sA"): (0, LIVE_CHILDREN),
    }


class FakeRun:
    def __init__(self, answers: Mapping[tuple[str, ...], tuple[int, str]]) -> None:
        self.answers = answers
        self.calls: list[tuple[tuple[str, ...], float]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        key = tuple(argv)
        self.calls.append((key, timeout))
        code, out = self.answers.get(key, (0, ""))
        return subprocess.CompletedProcess(list(argv), code, out, "")


def test_render_follows_the_spec_rule_order_per_slot() -> None:
    text = rendered()
    assert text == rendered()
    lines = text.splitlines()
    assert lines[0].startswith("# pf anchor com.apple/000.agent.workvm")
    assert "internet only on utun4" in lines[1]
    assert "500 Mbit/s (not enforced yet" in lines[2]
    assert lines[3] == "table <workvm_blocked> persist { \\"
    slot0 = lines.index("# slot 00 agentwvm00")
    assert lines.index("# slot 01 agentwvm01") > slot0
    assert lines[slot0 + 1 : slot0 + 9] == [
        "pass out quick on lo0 proto tcp from 127.0.0.1 to 127.0.0.1 port 47200 user 601 flags S/SA keep state",
        "pass out quick on lo0 proto tcp from 127.0.0.1 port 47200 to 127.0.0.1 user 601 no state",
        "block return out quick on lo0 proto { tcp udp } user 601",
        "block return out quick proto { tcp udp } from any to <workvm_blocked> user 601",
        "block return out quick proto tcp from any to any port 25 user 601",
        "pass out quick on utun4 proto { tcp udp } from any to any user 601 keep state"
        " (if-bound, max 4096, max-src-conn 2048, max-src-conn-rate 2000/10)",
        "block return out quick user 601",
        "# slot 01 agentwvm01",
    ]
    rules = [line for line in text.splitlines() if line.startswith(("pass", "block"))]
    # every filter rule names a slot account, except the four rules of the unattributed guard at the end
    assert all(" user 60" in line for line in rules[:-4])
    assert rules[-5] == "block return out quick user 602"
    assert all(line.endswith("user unknown") for line in rules[-4:])


def test_render_fail_closed_has_no_internet_rule() -> None:
    text = rendered(None)
    assert "fail-closed, no internet" in text
    assert "pass out quick on utun" not in text
    assert [line for line in text.splitlines() if line.startswith("pass")] == [
        "pass out quick on lo0 proto tcp from 127.0.0.1 to 127.0.0.1 port 47200 user 601 flags S/SA keep state",
        "pass out quick on lo0 proto tcp from 127.0.0.1 port 47200 to 127.0.0.1 user 601 no state",
        "pass out quick on lo0 proto tcp from 127.0.0.1 to 127.0.0.1 port 47201 user 602 flags S/SA keep state",
        "pass out quick on lo0 proto tcp from 127.0.0.1 port 47201 to 127.0.0.1 user 602 no state",
    ]
    assert text.endswith("block drop out quick proto udp from any to any user unknown\n")


def test_render_up_template_is_the_rendered_text_with_the_placeholder() -> None:
    template = firewall.render_up_template(SLOTS, 500)
    assert template.replace("@EGRESS@", EGRESS) == rendered()
    assert template.count("@EGRESS@") == 5  # the header, a pass rule per slot, the guard's two rules off the tunnel


def test_resolvers_are_two_public_addresses() -> None:
    import ipaddress  # noqa: PLC0415

    found = [ipaddress.IPv4Address(a) for a in firewall.resolvers()]
    assert len(found) == 2
    assert all(a.is_global for a in found)


def test_blocked_ranges_are_the_special_purpose_ranges() -> None:
    for cidr in (
        firewall._v4(10, 0, 0, 0, 8),
        firewall._v4(100, 64, 0, 0, 10),
        firewall._v4(127, 0, 0, 0, 8),
        firewall._v4(169, 254, 0, 0, 16),
        firewall._v4(198, 18, 0, 0, 15),
        firewall._v4(240, 0, 0, 0, 4),
    ):
        assert cidr in firewall.BLOCKED_V4
    for cidr in ("::1/128", "fc" + "00::/7", "fe" + "80::/10", "ff00::/8", "64:ff9b::/96", "::ffff:0:0/96"):
        assert cidr in firewall.BLOCKED_V6


def test_render_without_slots_holds_the_table_and_the_guard() -> None:
    text = firewall.render([], None, 1)
    rules = [line for line in text.splitlines() if line.startswith(("pass", "block"))]
    assert len(rules) == 4
    assert all(line.endswith("user unknown") for line in rules)
    assert "table <workvm_blocked> persist" in text


@pytest.mark.parametrize(
    ("slots", "field"),
    [
        ([Slot(i, f"a{i}", 601 + i, 47200 + i) for i in range(firewall.MAX_SLOTS + 1)], "slots"),
        ([Slot(firewall.MAX_SLOTS, "a", 601, 47200)], "index"),
        ([Slot(-1, "a", 601, 47200)], "index"),
        ([Slot(0, "a", 601, 47200), Slot(0, "b", 602, 47201)], "index"),
        ([Slot(0, "A", 601, 47200)], "account"),
        ([Slot(0, "a" * 33, 601, 47200)], "account"),
        ([Slot(0, "a", 500, 47200)], "uid"),
        ([Slot(0, "a", 2**31 + 1, 47200)], "uid"),
        ([Slot(0, "a", 601, 47200), Slot(1, "b", 601, 47201)], "uid"),
        ([Slot(0, "a", 601, 1023)], "ssh_port"),
        ([Slot(0, "a", 601, 65536)], "ssh_port"),
        ([Slot(0, "a", 601, 47200), Slot(1, "b", 602, 47200)], "ssh_port"),
    ],
)
def test_render_refuses_invalid_slots(slots: list[Slot], field: str) -> None:
    with pytest.raises(RunnerError) as caught:
        firewall.render(slots, EGRESS, 500)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_invalid", field)


@pytest.mark.parametrize(
    ("egress", "mbit", "field"),
    [
        ("en0", 500, "egress_interface"),
        ("utun", 500, "egress_interface"),
        ("utun1234", 500, "egress_interface"),
        ("utun4;", 500, "egress_interface"),
        ("", 500, "egress_interface"),
        (EGRESS, 0, "bandwidth_mbit"),
        (None, 100_001, "bandwidth_mbit"),
    ],
)
def test_render_refuses_invalid_network_input(egress: str | None, mbit: int, field: str) -> None:
    with pytest.raises(RunnerError) as caught:
        firewall.render(SLOTS, egress, mbit)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_invalid", field)


def test_egress_of_reads_the_internet_pass_rule() -> None:
    assert firewall.egress_of(LIVE_ANCHOR) == EGRESS
    assert firewall.egress_of(live_anchor(None)) is None
    assert firewall.egress_of("pass out quick on en0 proto tcp all user = 601\n") is None
    assert firewall.egress_of("") is None


def test_check_passes_on_the_healthy_filter() -> None:
    run = FakeRun(healthy())
    status = firewall.check(run, SLOTS, 500)
    assert status == firewall.Status((), EGRESS)
    assert status.internet
    order = [0, 1, 2, 5, 3, 4]
    assert [call for call, _ in run.calls] == [firewall.READ_COMMANDS[i] for i in order]
    assert all(timeout == firewall.PFCTL_TIMEOUT for _, timeout in run.calls)


def test_check_passes_fail_closed_without_internet() -> None:
    answers = healthy()
    answers[firewall.READ_COMMANDS[1]] = (0, live_anchor(None))
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert status == firewall.Status((), None)
    assert not status.internet


def test_check_with_problems_reports_no_internet() -> None:
    answers = healthy()
    answers[firewall.READ_COMMANDS[0]] = (0, "Status: Disabled\n")
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert status == firewall.Status(("pf_disabled",), EGRESS)
    assert not status.internet


def test_check_stops_when_pfctl_cannot_read() -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-s", "info")] = (1, "")
    run = FakeRun(answers)
    assert firewall.check(run, SLOTS, 500) == firewall.Status(("pfctl_failed",), None)
    assert len(run.calls) == 1


def test_check_reports_every_problem() -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-s", "info")] = (0, "Status: Disabled\n")
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, "")
    answers[("/sbin/pfctl", "-sr")] = (0, 'pass out quick all\nanchor "com.apple/*" all\n')
    answers[("/sbin/pfctl", "-s", "Interfaces", "-v")] = (0, "lo0 (skip)\nen0\n")
    table = ("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")
    answers[table] = (0, f"   {firewall.BLOCKED_V4[1]}\n")
    answers[("/sbin/pfctl", "-a", "com.apple", "-sA")] = (0, "  com.apple/200.AirDrop\n")
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == (
        "pf_disabled",
        "anchor_missing",
        "not_hooked",
        "not_first",
        "skip_lo0",
        "table_stale",
    )


def test_check_fails_closed_on_failing_commands() -> None:
    answers = {key: (1, out) for key, (_, out) in healthy().items()}
    answers[("/sbin/pfctl", "-s", "info")] = (0, LIVE_INFO)
    assert firewall.check(FakeRun(answers), SLOTS, 500) == firewall.Status(
        ("anchor_missing", "not_hooked", "not_first", "skip_lo0", "table_stale"), None, ("unreadable",)
    )


@pytest.mark.parametrize(
    "live",
    [
        LIVE_ANCHOR.replace("port = smtp", "port = 26", 1),
        LIVE_ANCHOR.replace("user = 602", "user = 603", 1),
        LIVE_ANCHOR.replace("on utun4 proto udp", "on utun5 proto udp", 1),
        LIVE_ANCHOR.replace("pass out quick on utun4 proto tcp", "pass out quick on en0 proto tcp", 1),
        "\n".join(live_rules(601, 47200)) + "\n",
        LIVE_ANCHOR.replace("block return out quick all user = 602", "block drop out quick all user = 602"),
        "\n".join(live_rules(601, 47200) + live_rules(602, 47201, None)) + "\n",
    ],
)
def test_check_detects_an_anchor_mismatch(live: str) -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, live)
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ("anchor_mismatch",)


BUSY = "pfctl: DIOCGETRULE: Resource busy\n"
NOTICE = "No ALTQ support in kernel\nALTQ related functions disabled\n"
"""What macOS' pfctl writes to stderr on every call."""


class Reloading:
    """The filter while something loads it: the reads of `command` take `reads` (stdout, stderr) in turn, the last one
    for good; every other command answers as the healthy filter. pfctl exits 0 also for a listing a load cut off."""

    def __init__(self, command: Sequence[str], reads: Sequence[tuple[str, str]]) -> None:
        self.command = tuple(command)
        self.left = list(reads)
        self.asked = 0

    def __call__(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        if tuple(argv) != self.command:
            return subprocess.CompletedProcess(list(argv), 0, healthy()[tuple(argv)][1], NOTICE)
        self.asked += 1
        out, err = self.left.pop(0) if len(self.left) > 1 else self.left[0]
        return subprocess.CompletedProcess(list(argv), 0, out, NOTICE + err)


def cut(text: str, rules: int) -> str:
    return "".join(text.splitlines(keepends=True)[:rules])


@pytest.mark.parametrize("rules", range(len(LIVE_ANCHOR.splitlines())))
@pytest.mark.parametrize("after", [EGRESS, "utun7", None])
def test_check_reads_a_listing_again_that_a_load_cut_off(rules: int, after: str | None) -> None:
    """2026-12-24: the watcher loaded the anchor again while the runner listed it. The kernel refuses the rest of such
    a listing, pfctl prints the rules so far and exits 0; the check took them for the whole filter and every work VM
    of the device was deleted (red before: `anchor_mismatch`, `anchor_missing` without a rule). The rules in effect
    are read again, whatever the load changed."""
    run = Reloading(firewall.READ_COMMANDS[1], [(cut(LIVE_ANCHOR, rules), BUSY), (live_anchor(after), "")])
    assert firewall.check(run, SLOTS, 500) == firewall.Status((), after)
    assert run.asked == 2


def test_check_of_a_listing_cut_every_time_fails_closed() -> None:
    run = Reloading(firewall.READ_COMMANDS[1], [(cut(LIVE_ANCHOR, 12), BUSY)])
    assert firewall.check(run, SLOTS, 500) == firewall.Status(("anchor_unread",), None)
    assert run.asked == firewall.LISTING_READS


def test_check_after_a_cut_listing_judges_the_whole_one() -> None:
    """The load that cut the listing brought a wrong anchor: it fails like any other."""
    wrong = LIVE_ANCHOR.replace("user = 602", "user = 603", 1)
    run = Reloading(firewall.READ_COMMANDS[1], [(cut(LIVE_ANCHOR, 5), BUSY), (wrong, "")])
    assert firewall.check(run, SLOTS, 500).problems == ("anchor_mismatch",)


def test_check_never_reads_again_what_a_cut_listing_refutes() -> None:
    """A rule nobody rendered was in effect: the next listing, though right, does not undo that."""
    foreign = "pass out quick all user = 601\n" + cut(LIVE_ANCHOR, 5)
    run = Reloading(firewall.READ_COMMANDS[1], [(foreign, BUSY), (LIVE_ANCHOR, "")])
    status = firewall.check(run, SLOTS, 500)
    assert (status.problems, run.asked) == (("anchor_mismatch",), 1)
    assert status.anchor_additional == ("1*pass-out-quick-slot",)


@pytest.mark.parametrize("error", ["", "pfctl: DIOCGETRULE: Invalid argument\n"])
def test_check_never_reads_a_short_listing_again_that_no_load_cut_off(error: str) -> None:
    """Rules are missing and nothing shows a load: the filter is wrong, at the first read."""
    run = Reloading(firewall.READ_COMMANDS[1], [(cut(LIVE_ANCHOR, 12), error), (LIVE_ANCHOR, "")])
    assert firewall.check(run, SLOTS, 500).problems == ("anchor_mismatch",)
    assert run.asked == 1


@pytest.mark.parametrize(
    ("reads", "problems", "asked"),
    [
        ([("", BUSY), (LIVE_MAIN, "")], (), 2),
        ([(cut(LIVE_MAIN, 1), BUSY), (LIVE_MAIN, "")], (), 2),
        ([(cut(LIVE_MAIN, 2), BUSY), (LIVE_MAIN, "")], (), 2),
        ([("", BUSY)], ("main_unread",), firewall.LISTING_READS),
        ([("", BUSY), ("", "")], ("not_hooked",), 2),
        ([('anchor "other" all\n', BUSY), (LIVE_MAIN, "")], ("not_hooked",), 1),
        ([("pass out quick all\n", BUSY), (LIVE_MAIN, "")], ("not_hooked",), 1),
    ],
)
def test_check_reads_a_cut_listing_of_the_main_ruleset_again(
    reads: list[tuple[str, str]], problems: tuple[str, ...], asked: int
) -> None:
    """The Cloudflare client changes the main ruleset at runtime: the same cut, there `not_hooked`."""
    run = Reloading(firewall.READ_COMMANDS[2], reads)
    assert firewall.check(run, SLOTS, 500) == firewall.Status(problems, EGRESS)
    assert run.asked == asked


@pytest.mark.parametrize(
    ("live", "missing", "additional"),
    [
        (
            LIVE_ANCHOR.replace("user = 602", "user = 603", 1),
            ("1*pass-out-quick-lo0-tcp-port_ssh-slot",),
            ("1*pass-out-quick-lo0-tcp-port_ssh-other",),
        ),
        (
            LIVE_ANCHOR.replace("port = smtp", "port = 26"),
            ("2*block-return-out-quick-tcp-port_25-slot",),
            ("2*block-return-out-quick-tcp-port_other-slot",),
        ),
        (
            live_slots(),
            (
                "1*block-out-quick-not_tunnel-tcp-syn-unknown",
                "1*block-out-quick-not_tunnel-udp-unknown",
                "1*block-out-quick-tcp-blocked_table-syn-unknown",
                "1*block-out-quick-udp-blocked_table-unknown",
            ),
            (),
        ),
        (LIVE_ANCHOR + "pass in on en0 proto gre all\n", (), ("1*pass-in-interface-proto-any_user",)),
        (
            LIVE_ANCHOR + "block drop out quick proto tcp from any to <mine> flags S/S user = 601\n",
            (),
            ("1*block-out-quick-tcp-other_table-flags-slot",),
        ),
    ],
)
def test_a_mismatch_names_what_deviates(live: str, missing: tuple[str, ...], additional: tuple[str, ...]) -> None:
    answers = healthy()
    answers[firewall.READ_COMMANDS[1]] = (0, live)
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert status == firewall.Status(("anchor_mismatch",), EGRESS, (), missing, additional)


def test_a_mismatch_names_a_bounded_number_of_kinds_and_nothing_of_the_device() -> None:
    answers = healthy()
    internet = f"pass out quick on {EGRESS} proto tcp all user = 601 flags S/SA keep state\n"
    answers[firewall.READ_COMMANDS[1]] = (0, internet + "pass out quick on en0 all user = 601\n")
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert status.anchor_additional == ("1*pass-out-quick-interface-slot",)
    assert len(status.anchor_missing) == firewall.DEVIATION_KINDS + 1
    assert status.anchor_missing[-1].endswith("*more")
    counts = [int(kind.split("*")[0]) for kind in status.anchor_missing]
    assert sum(counts) == len(firewall._rule_signatures(rendered())) - 1
    named = " ".join((*status.anchor_missing, *status.anchor_additional))
    assert not any(inner in named for inner in ("601", "602", "47200", "47201", "utun", "en0", "127.", "agentwvm"))


def test_check_without_slots_needs_the_guard() -> None:
    """Without slots the anchor still holds the unattributed guard: an empty anchor is missing protection."""
    answers = healthy()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, "")
    assert firewall.check(FakeRun(answers), [], 500).problems == ("anchor_missing",)
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, live_guard(None))
    assert firewall.check(FakeRun(answers), [], 500) == firewall.Status((), None)
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, LIVE_ANCHOR)
    assert firewall.check(FakeRun(answers), [], 500).problems == ("anchor_mismatch",)


@pytest.mark.parametrize(
    "main",
    [
        "",
        'scrub-anchor "com.apple/*" all\nanchor "com.cloudflare.warp_svc" all\n',
        'anchor "com.cloudflare.warp_svc" all\nanchor "com.apple/*" all\n',
        'pass quick on en0 all\nanchor "com.apple/*" all\n',
        'pass in quick on en0 all\nanchor "com.apple/*" all\n',
        'anchor "other" all\nanchor "com.apple/*" all\n',
    ],
)
def test_check_requires_the_hook_before_the_client_and_any_pass_quick(main: str) -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-sr")] = (0, main)
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ("not_hooked",)
    assert not firewall.hooked(main)


@pytest.mark.parametrize(
    "main",
    [LIVE_MAIN + "pass out quick on en0 all\npass in all\n", 'anchor "com.apple/*" all\n'],
)
def test_check_accepts_a_pass_quick_after_the_hook_and_no_client(main: str) -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-sr")] = (0, main)
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ()


@pytest.mark.parametrize(
    ("listing", "first"),
    [
        (LIVE_CHILDREN, True),
        (f"\n  {ANCHOR}\n", True),
        (f"  com.apple/000.aaa\n  {ANCHOR}\n", False),
        ("", False),
        ("  com.apple/000.agent.workvm.x\n", False),
    ],
)
def test_first_child_needs_our_anchor_first(listing: str, first: bool) -> None:
    assert firewall.first_child(listing) is first


def test_check_reports_another_first_child() -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-a", "com.apple", "-sA")] = (0, f"  com.apple/000.aaa\n  {ANCHOR}\n")
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ("not_first",)


def test_preflight_needs_the_hook_and_reads_only() -> None:
    run = FakeRun({("/sbin/pfctl", "-sr"): (0, LIVE_MAIN)})
    assert firewall.preflight(run) == []
    assert [call for call, _ in run.calls] == [("/sbin/pfctl", "-sr")]
    assert firewall.preflight(FakeRun({("/sbin/pfctl", "-sr"): (0, 'anchor "com.cloudflare.warp_svc" all\n')})) == [
        "not_hooked"
    ]
    assert firewall.preflight(FakeRun({("/sbin/pfctl", "-sr"): (1, "")})) == ["pfctl_failed"]


# `pfctl -a com.apple/000.agent.workvm -sr` of one slot as loaded on a test device whose client interface is utun4
# (KOR-29 rehearsal 2026-11-24): pfctl's optimizer regroups the rules by protocol and prints its own state options.
PF_LOADED = (
    """\
pass out quick on lo0 inet proto tcp from 127.0.0.1 to 127.0.0.1 port = 47200 user = 601 flags S/SA keep state
pass out quick on lo0 inet proto tcp from 127.0.0.1 port = 47200 to 127.0.0.1 user = 601 no state
block return out quick on lo0 proto tcp all user = 601
block return out quick proto tcp from any to <workvm_blocked> user = 601
block return out quick proto tcp from any to any port = 25 user = 601
block return out quick on lo0 proto udp all user = 601
block return out quick proto udp from any to <workvm_blocked> user = 601
pass out quick on utun4 proto tcp all user = 601 flags S/SA keep state (max 4096, source-track rule, \
max-src-conn 2048, max-src-conn-rate 2000/10, if-bound, adaptive.start 2454, adaptive.end 4908, src.track 10)
pass out quick on utun4 proto udp all user = 601 keep state (max 4096, source-track rule, max-src-conn 2048, \
max-src-conn-rate 2000/10, if-bound, adaptive.start 2454, adaptive.end 4908, src.track 10)
block return out quick all user = 601
""".replace("\\\n", "")
    + live_guard("utun4")
)
# `pfctl -t workvm_blocked -T show` as pf prints it: indented, hosts without a length, mapped addresses dotted
PF_TABLE = "".join(
    f"   {entry}\n"
    for entry in (
        *(e.removesuffix("/32") for e in firewall.BLOCKED_V4),
        *(
            e.removesuffix("/128").replace("::ffff:0:0/96", f"::ffff:{ipaddress.IPv4Address(0)}/96")
            for e in firewall.BLOCKED_V6
        ),
    )
)


@pytest.mark.parametrize("egress", ["utun4", "utun0", "utun17"])
def test_check_passes_on_pf_output_with_any_tunnel_name(egress: str) -> None:
    slot = [Slot(0, "agentwvm00", 601, 47200)]
    answers = healthy()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, PF_LOADED.replace("utun4", egress))
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (0, PF_TABLE)
    assert firewall.check(FakeRun(answers), slot, 500) == firewall.Status((), egress)
    # the same rules in another grouping are the same filter; a missing rule is not
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, "".join(reversed(PF_LOADED.splitlines(keepends=True))))
    assert firewall.check(FakeRun(answers), slot, 500).problems == ()
    broken = PF_LOADED.replace("block return out quick proto udp from any to <workvm_blocked> user = 601\n", "")
    answers[("/sbin/pfctl", "-a", ANCHOR, "-sr")] = (0, broken)
    assert firewall.check(FakeRun(answers), slot, 500).problems == ("anchor_mismatch",)


PRIVATE = ipaddress.ip_network(firewall.BLOCKED_V4[1])  # the 10/8 network


def test_check_names_the_ranges_the_table_lacks() -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (
        0,
        PF_TABLE.replace(f"   {PRIVATE}\n", f"   {next(PRIVATE.subnets())}\n"),
    )
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert (status.problems, status.table_missing) == (("table_stale",), (str(PRIVATE),))
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (
        0,
        f"   {PRIVATE.supernet()}\n" + PF_TABLE,
    )
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ()  # a wider entry covers it
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (1, "")
    status = firewall.check(FakeRun(answers), SLOTS, 500)
    assert (status.problems, status.table_missing) == (("table_stale",), ("unreadable",))


def test_check_table_ignores_noise_and_needs_every_range() -> None:
    answers = healthy()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (
        0,
        "No ALTQ support in kernel\n" + LIVE_TABLE + "   198.51.100.7\n",
    )
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ()
    answers[("/sbin/pfctl", "-a", ANCHOR, "-t", "workvm_blocked", "-T", "show")] = (
        0,
        LIVE_TABLE.replace(f"   {firewall.BLOCKED_V6[-1]}\n", ""),
    )
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ("table_stale",)


def test_sudo_run_prefixes_sudo_non_interactive() -> None:
    run = FakeRun({})
    firewall.sudo_run(run)(["/sbin/pfctl", "-s", "info"], 3.0)
    assert run.calls == [(("/usr/bin/sudo", "-n", "/sbin/pfctl", "-s", "info"), 3.0)]


def test_without_legacy_lines_removes_only_the_earlier_installers_lines() -> None:
    apple = (
        'scrub-anchor "com.apple/*"\nanchor "com.apple/*"\nload anchor "com.apple" from "/etc/pf.anchors/com.apple"\n'
    )
    legacy = 'anchor "agent.workvm"\n' + apple + 'load anchor "agent.workvm" from "/etc/pf.anchors/agent.workvm"\n'
    assert firewall.without_legacy_lines(legacy) == apple
    assert firewall.without_legacy_lines(apple) is apple
    assert firewall.without_legacy_lines("") == ""


def test_daemon_plist_keeps_the_watcher_alive() -> None:
    data = plistlib.loads(firewall.daemon_plist().encode())
    assert data == {
        "Label": "swiss.dfx.agent-runner.pf",
        "ProgramArguments": ["/etc/pf.anchors/agent.workvm.watch"],
        "RunAtLoad": True,
        "KeepAlive": True,
    }  # ADR-2020 ML-02: no resource limit key (it would also set the machine's `kern.max*`); the script bounds itself


def test_the_watcher_bounds_itself_first(tmp_path: Path) -> None:
    """ADR-2020 L3: the watcher's first lines leave no core file and `rlimits.DAEMON_FILES` open files, soft and hard,
    for itself and every `pfctl`, `warp-cli` and `route` it starts; a system that refuses that keeps the current soft
    limit as both."""
    script = firewall.watch_script(SLOTS)
    head = script.split("PATH=", 1)[0]
    assert head.endswith(rlimits.shell_limits())
    probe = tmp_path / "probe"
    probe.write_text(head + 'echo "$(ulimit -c) $(ulimit -S -n) $(ulimit -H -n)"\n')
    done = subprocess.run(["/bin/sh", str(probe)], capture_output=True, text=True, timeout=30, check=False)
    core, soft, hard = done.stdout.split()
    assert core == "0"
    assert soft == hard
    assert int(soft) <= rlimits.DAEMON_FILES
    # a hard limit below the wanted value, which only root may raise: an unprivileged shell keeps its soft limit as both
    refused = tmp_path / "refused"
    refused.write_text("ulimit -n 64\n" + rlimits.shell_limits() + 'echo "$(ulimit -S -n) $(ulimit -H -n)"\n')
    done = subprocess.run(["/bin/sh", str(refused)], capture_output=True, text=True, timeout=30, check=False)
    expected = str(rlimits.DAEMON_FILES) if os.geteuid() == 0 else "64"
    assert done.stdout.split() == [expected, expected]


def test_install_plan_loads_only_the_anchor_never_the_main_ruleset() -> None:
    plan = firewall.install_plan(SLOTS, 500)
    path = "/etc/pf.anchors/agent.workvm"
    assert plan[0] == InstallStep("write", path, rendered(None))
    assert plan[1].argv == ("/sbin/pfctl", "-a", ANCHOR, "-n", "-f", path)
    assert plan[2] == InstallStep("write", f"{path}.sample", firewall.render(SLOTS, "utun0", 500))
    assert plan[3].argv == ("/sbin/pfctl", "-a", ANCHOR, "-n", "-f", f"{path}.sample")
    assert plan[4] == InstallStep("write", f"{path}.up", firewall.render_up_template(SLOTS, 500))
    assert plan[5] == InstallStep("write", f"{path}.watch", firewall.watch_script(SLOTS), mode=0o755)
    assert plan[6].path == "/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist"
    assert plan[7].argv == ("/sbin/pfctl", "-a", ANCHOR, "-f", path)
    # the watcher is reloaded and waited for, never booted out and bootstrapped blindly (HOT-57)
    assert plan[8:] == [InstallStep("reload", "/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist")]
    assert [s.may_fail for s in plan] == [False] * 9
    for step in plan:
        assert "/etc/pf.conf" not in step.argv
        assert step.path != "/etc/pf.conf"
        if step.action == "run" and step.argv[0] == "/sbin/pfctl":
            assert step.argv[1:3] == ("-a", ANCHOR)  # never the main ruleset
    assert "/opt/warp-cli" in firewall.install_plan(SLOTS, 500, warp_cli="/opt/warp-cli")[5].content


def test_uninstall_plan_stops_the_watcher_first_and_never_loads_pf_conf() -> None:
    plan = firewall.uninstall_plan()
    assert plan[0] == InstallStep("unload", "/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist")
    assert plan[3] == InstallStep("run", argv=("/sbin/pfctl", "-a", ANCHOR, "-F", "all"), may_fail=True)
    removed = [step.path for step in plan if step.action == "remove"]
    assert removed == [
        "/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist",
        "/etc/pf.anchors/agent.workvm.watch",
        "/etc/pf.anchors/agent.workvm",
        "/etc/pf.anchors/agent.workvm.sample",
        "/etc/pf.anchors/agent.workvm.up",
        "/var/run/agent.workvm.state",
        "/etc/pf.anchors/agent.workvm.dnctl",
    ]
    assert plan[-1] == InstallStep("unpatch", "/etc/pf.conf")
    assert not any(step.action == "run" and "/etc/pf.conf" in step.argv for step in plan)


# -- watcher: the real script under /bin/sh with stub commands -------------------------------------------------


def _stub(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def run_watcher(
    tmp_path: Path,
    warp: Sequence[str],
    route: Sequence[str],
    rounds: int,
    *,
    pf_fails: int = 0,
    pf_on: bool = True,
    enable_works: bool = True,
    mains: Sequence[str] = (),
    anchor_empty_at: Sequence[int] = (),
    unordered_at: Sequence[int] = (),
    client_seconds: int = 5,
    log_guard: bool = False,
) -> str:
    """Run the watcher for `rounds` rounds; round i answers `warp[i]` / `route[i]` and the main ruleset `mains[i]`
    (default `LIVE_MAIN`); in the rounds of `anchor_empty_at` the anchor reads empty. Returns the stub log, with the
    guard's tunnel rules of every load (`  guard: ...`) when `log_guard`."""
    (tmp_path / "warp").write_text("".join(f"{line}\n" for line in warp))
    (tmp_path / "route").write_text("".join(f"{line}\n" for line in route))
    for index in range(rounds):
        main = mains[index] if index < len(mains) else LIVE_MAIN
        (tmp_path / f"main.{index + 1}").write_text(main)
    (tmp_path / "empty").write_text("".join(f"{n}\n" for n in anchor_empty_at))
    (tmp_path / "unordered").write_text("".join(f"{n}\n" for n in unordered_at))
    (tmp_path / "pf_fails").write_text(str(pf_fails))
    (tmp_path / "pf_info").write_text("Status: Enabled for 1 days\n" if pf_on else "Status: Disabled\n")
    log = tmp_path / "log"
    warp_cli = _stub(
        tmp_path / "warp-cli",
        f'''n=$(cat "{tmp_path}/n")
[ "$1 $2" = "--accept-tos status" ] || exit 2
answer=$(sed -n "${{n}}p" "{tmp_path}/warp")
[ "$answer" = fail ] && exit 1
[ "$answer" = hang ] && exec sleep 30
echo "$answer"
''',
    )
    route_stub = _stub(
        tmp_path / "route-stub",
        f'''echo "route $*" >> "{log}"
n=$(cat "{tmp_path}/n"); iface=$(sed -n "${{n}}p" "{tmp_path}/route")
printf \'   route to: x\\n  interface: %s\\n\' "$iface"
''',
    )
    enable = f'echo "Status: Enabled" > "{tmp_path}/pf_info"' if enable_works else "exit 1"
    pfctl = _stub(
        tmp_path / "pfctl",
        f'''if [ "$1" = -s ]; then cat "{tmp_path}/pf_info"; exit 0; fi
if [ "$1" = -sr ]; then
  n=$(cat "{tmp_path}/n" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "{tmp_path}/n"
  if [ "$n" -gt {rounds} ]; then
    cp "{tmp_path}/state" "{tmp_path}/state.seen" 2>/dev/null
    kill -TERM "$(cat "{tmp_path}/pid")"; exit 1
  fi
  cat "{tmp_path}/main.$n"; exit 0
fi
if [ "$1" = -E ]; then echo "pfctl -E" >> "{log}"; {enable}; exit 0; fi
if [ "$3" = -sA ]; then
  n=$(cat "{tmp_path}/n")
  grep -qx "$n" "{tmp_path}/unordered" && echo "  com.apple/000.aaa"
  echo "  {ANCHOR}"
  exit 0
fi
if [ "$3" = -sr ]; then
  n=$(cat "{tmp_path}/n")
  grep -qx "$n" "{tmp_path}/empty" || echo "block return out quick all user = 601"
  exit 0
fi
echo "pfctl $*" >> "{log}"
if [ "$5" = - ]; then
  text=$(cat)
  printf \'%s\\n\' "$text" | sed \'s/^/  stdin: /\' | grep "pass out quick on utun" | head -1 >> "{log}"
  [ {int(log_guard)} = 1 ] && printf \'%s\\n\' "$text" | grep " on ! " | sed \'s/^/  guard: /\' >> "{log}"
fi
fails=$(cat "{tmp_path}/pf_fails")
if [ "$1" = -q ] && [ "$fails" -gt 0 ]; then echo $((fails - 1)) > "{tmp_path}/pf_fails"; exit 1; fi
exit 0
''',
    )
    pkill = _stub(tmp_path / "pkill", f'echo "pkill $*" >> "{log}"\n')
    (tmp_path / "down").write_text(rendered(None))
    (tmp_path / "up").write_text(firewall.render_up_template(SLOTS, 500))
    script = firewall.watch_script(
        SLOTS,
        warp_cli,
        pfctl=pfctl,
        pkill=pkill,
        route=route_stub,
        anchor_path=str(tmp_path / "down"),
        anchor_up_path=str(tmp_path / "up"),
        state_path=str(tmp_path / "state"),
        seconds=0,
        client_seconds=client_seconds,
    )
    watcher = _stub(tmp_path / "watch", script.removeprefix("#!/bin/sh\n"))
    log.write_text("")
    # the stub ends the watcher itself (its own parent may be a command substitution's subshell)
    start = f'echo $$ > "{tmp_path}/pid"; exec /bin/sh "{watcher}"'
    result = subprocess.run(["/bin/sh", "-c", start], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 143  # ended by the stub's TERM after the last round, through its trap
    # HOT-57: a watcher that ends leaves no state behind (`state.seen` is the state the stub saw before it ended it)
    assert not (tmp_path / "state").exists()
    assert not (tmp_path / "state.new").exists()
    return log.read_text()


CONNECTED = "Status update: Connected"
TCP_UDP_601 = (
    "  stdin: pass out quick on {} proto {{ tcp udp }} from any to any user 601 keep state"
    " (if-bound, max 4096, max-src-conn 2048, max-src-conn-rate 2000/10)"
)


def loads(log: str) -> list[str]:
    return [line for line in log.splitlines() if line.startswith(("pfctl -q", "  stdin"))]


def test_watcher_loads_the_tunnel_interface_and_writes_its_state(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED, CONNECTED], ["utun4", "utun4"], rounds=2).splitlines()
    probe = firewall.resolvers()[0]
    assert log[0] == f"route -n get {probe}"
    assert log[1] == f"pfctl -q -a {ANCHOR} -f -"
    assert log[2] == TCP_UDP_601.format("utun4")
    assert log[3:] == [f"route -n get {probe}"]  # unchanged: no reload in round two
    assert (tmp_path / "state.seen").read_text() == "ok utun4\n"


def test_watcher_falls_back_to_the_fail_closed_anchor(tmp_path: Path) -> None:
    log = run_watcher(
        tmp_path,
        [CONNECTED, "Status update: Disconnected", "fail", CONNECTED, CONNECTED],
        ["utun4", "", "", "en0", "utun12"],
        rounds=5,
    )
    down = f"pfctl -q -a {ANCHOR} -f {tmp_path}/down"
    assert loads(log) == [
        f"pfctl -q -a {ANCHOR} -f -",
        TCP_UDP_601.format("utun4"),
        down,
        f"pfctl -q -a {ANCHOR} -f -",
        TCP_UDP_601.format("utun12"),
    ]
    assert (tmp_path / "state.seen").read_text() == "ok utun12\n"


def test_watcher_takes_a_client_that_does_not_answer_as_disconnected(tmp_path: Path) -> None:
    """A hanging `warp-cli` is killed after `client_seconds`: the round goes on fail-closed and writes its state."""
    started = time.monotonic()
    log = run_watcher(tmp_path, ["hang", CONNECTED], ["utun4", "utun4"], rounds=2, client_seconds=1)
    assert time.monotonic() - started < 20
    assert loads(log)[:1] == [f"pfctl -q -a {ANCHOR} -f {tmp_path}/down"]
    assert (tmp_path / "state.seen").read_text() == "ok utun4\n"
    assert not (tmp_path / "state.client").exists()


def test_watcher_writes_the_fail_closed_state(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, ["Status update: Disconnected"], [""], rounds=1)
    assert loads(log) == [f"pfctl -q -a {ANCHOR} -f {tmp_path}/down"]
    assert (tmp_path / "state.seen").read_text() == "ok -\n"


def test_watcher_retries_a_failed_load_and_refreshes(tmp_path: Path) -> None:
    rounds = firewall.WATCH_REFRESH + 3
    log = run_watcher(tmp_path, [CONNECTED] * rounds, ["utun4"] * rounds, rounds=rounds, pf_fails=1)
    # round 1 fails, round 2 loads, round 2 + WATCH_REFRESH reloads
    assert len([line for line in log.splitlines() if line.startswith("pfctl -q")]) == 3


def test_watcher_reloads_an_anchor_someone_flushed(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED] * 3, ["utun4"] * 3, rounds=3, anchor_empty_at=[3])
    assert len([line for line in log.splitlines() if line.startswith("pfctl -q")]) == 2


@pytest.mark.parametrize(
    "main",
    [
        'scrub-anchor "com.apple/*" all\nanchor "com.cloudflare.warp_svc" all\n',
        'anchor "com.cloudflare.warp_svc" all\nanchor "com.apple/*" all\n',
        'pass out quick all\nanchor "com.apple/*" all\n',
        'pass quick on en0 all\nanchor "com.apple/*" all\n',
        'anchor "other" all\nanchor "com.apple/*" all\n',
    ],
)
def test_watcher_stops_the_slots_without_an_effective_hook(tmp_path: Path, main: str) -> None:
    log = run_watcher(tmp_path, [CONNECTED] * 3, ["utun4"] * 3, rounds=3, mains=[LIVE_MAIN, main, LIVE_MAIN])
    lines = log.splitlines()
    kills = ["pkill -KILL -u agentwvm00", "pkill -KILL -u agentwvm01"]
    assert [line for line in lines if line.startswith("pkill")] == kills  # only in round two
    first_kill = lines.index(kills[0])
    # round two loads nothing; when the hook is back, round three loads the anchor again
    assert [line for line in lines[:first_kill] if line.startswith("pfctl -q")] == [f"pfctl -q -a {ANCHOR} -f -"]
    assert [line for line in lines[first_kill:] if line.startswith("pfctl -q")] == [f"pfctl -q -a {ANCHOR} -f -"]
    assert (tmp_path / "state.seen").read_text() == "ok utun4\n"


def test_watcher_stops_the_slots_when_another_child_comes_first(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED] * 2, ["utun4"] * 2, rounds=2, unordered_at=[2])
    lines = log.splitlines()
    assert [line for line in lines if line.startswith("pkill")] == [
        "pkill -KILL -u agentwvm00",
        "pkill -KILL -u agentwvm01",
    ]
    assert lines.index("pkill -KILL -u agentwvm00") > lines.index(f"pfctl -q -a {ANCHOR} -f -")
    assert (tmp_path / "state.seen").read_text() == "unordered\n"


def test_watcher_writes_unhooked_while_the_hook_is_missing(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED], ["utun4"], rounds=1, mains=[""])
    assert loads(log) == []
    assert (tmp_path / "state.seen").read_text() == "unhooked\n"
    assert "route" not in log  # the client is not even asked


def test_watcher_enables_pf_again_when_it_was_disabled(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED, CONNECTED], ["utun4", "utun4"], rounds=2, pf_on=False)
    assert log.splitlines().count("pfctl -E") == 1
    assert (tmp_path / "state.seen").read_text() == "ok utun4\n"


def test_watcher_stops_the_slots_while_pf_stays_disabled(tmp_path: Path) -> None:
    log = run_watcher(tmp_path, [CONNECTED], ["utun4"], rounds=1, pf_on=False, enable_works=False)
    assert log.splitlines()[:3] == ["pfctl -E", "pkill -KILL -u agentwvm00", "pkill -KILL -u agentwvm01"]
    assert (tmp_path / "state.seen").read_text() == "unhooked\n"


def test_watch_script_refuses_invalid_slots() -> None:
    with pytest.raises(RunnerError, match="uid"):
        firewall.watch_script([Slot(0, "a", 1, 47200)])


class Files:
    def __init__(self, pf_conf: str) -> None:
        self.content = {"/etc/pf.conf": pf_conf}
        self.writes: list[tuple[str, int]] = []
        self.removed: list[str] = []

    def write(self, path: str, content: str, mode: int) -> None:
        self.content[path] = content
        self.writes.append((path, mode))

    def read(self, path: str) -> str:
        return self.content[path]

    def remove(self, path: str) -> None:
        self.content.pop(path, None)
        self.removed.append(path)


LAUNCHCTL = "/bin/launchctl"
JOB = "system/swiss.dfx.agent-runner.pf"
PLIST = "/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist"
NOT_FOUND = 'Could not find service "swiss.dfx.agent-runner.pf" in domain for system\n'


class Launchd:
    """A double of `launchctl` for the watcher's LaunchDaemon (HOT-57), as launchd behaves on macOS:

    - `bootout` of a loaded job answers at once, but the old watcher still ends its round: `print` shows the job for
      `ending` more calls (`state = running`), then launchd no longer knows it (exit 113);
    - a `bootstrap` while the job is still known fails (`Bootstrap failed: 5: Input/output error`);
    - the first `lost` bootstraps answer 0 and do not stick (the job is unknown at the next `print`) - the state the
      incident left: plist written, nothing loaded, no watcher process;
    - a bootstrapped job shows `spawn scheduled` for `starts` prints, then `running` (never with `never_runs`).

    Every other command (pfctl) answers 0 with no output; `calls` keeps every argv."""

    def __init__(
        self, *, loaded: bool = True, ending: int = 0, lost: int = 0, starts: int = 0, never_runs: bool = False
    ) -> None:
        self.job: str | None = "running" if loaded else None
        self.ending = ending
        self.lost = lost
        self.starts = starts
        self.never_runs = never_runs
        self.left = 0
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        key = tuple(argv)
        self.calls.append(key)
        assert timeout > 0
        code, out = 0, ""
        if key == (LAUNCHCTL, "bootout", JOB):
            if self.job is None:
                code, out = 3, "Boot-out failed: 3: No such process\n"
            else:
                self.job, self.left = "ending", self.ending
        elif key == (LAUNCHCTL, "bootstrap", "system", PLIST):
            if self.job is not None:
                code, out = 5, "Bootstrap failed: 5: Input/output error\n"
            elif self.lost:
                self.lost -= 1
            else:
                self.job, self.left = "starting", self.starts
        elif key == (LAUNCHCTL, "print", JOB):
            code, out = self.print()
        return subprocess.CompletedProcess(list(argv), code, out, "")

    def print(self) -> tuple[int, str]:
        if self.job == "ending":
            if self.left == 0:
                self.job = None
            else:
                self.left -= 1
                return 0, f"{JOB} = {{\n\tactive count = 1\n\tstate = running\n}}\n"
        if self.job is None:
            return 113, NOT_FOUND
        if self.job == "starting" and (self.never_runs or self.left > 0):
            self.left -= 1
            return 0, f"{JOB} = {{\n\tstate = spawn scheduled\n}}\n"
        self.job = "running"
        return 0, f"{JOB} = {{\n\tactive count = 1\n\tpath = {PLIST}\n\tstate = running\n}}\n"

    def verbs(self) -> list[str]:
        return [key[1] for key in self.calls if key[0] == LAUNCHCTL]


def test_apply_writes_and_runs_without_touching_pf_conf() -> None:
    files = Files("pass in all\n")
    launchd = Launchd(loaded=False)
    slept: list[float] = []
    firewall.apply(
        firewall.install_plan(SLOTS, 500), launchd, files.write, files.read, files.remove, sleep=slept.append
    )
    assert files.writes == [
        ("/etc/pf.anchors/agent.workvm", 0o644),
        ("/etc/pf.anchors/agent.workvm.sample", 0o644),
        ("/etc/pf.anchors/agent.workvm.up", 0o644),
        ("/etc/pf.anchors/agent.workvm.watch", 0o755),
        ("/Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist", 0o644),
    ]
    assert files.content["/etc/pf.conf"] == "pass in all\n"
    assert launchd.verbs() == ["bootout", "print", "bootstrap", "print"]
    assert len(launchd.calls) == 7  # three pfctl calls
    assert files.removed == ["/var/run/agent.workvm.state"]
    assert slept == []


# -- the watcher's reload (HOT-57) against the launchd double ----------------------------------------------------


def test_reload_waits_for_the_old_watcher_and_retries_a_bootstrap_that_did_not_stick() -> None:
    """The incident's sequence: `bootout` answers while the old watcher still ends, and a `bootstrap` right then does
    not stick. The reload waits until launchd forgot the old job, removes the old state, bootstraps again when the job
    does not appear, and returns only once launchd runs it."""
    launchd = Launchd(ending=3, lost=1, starts=2)
    removed: list[str] = []
    slept: list[float] = []

    def remove(path: str) -> None:
        assert "bootstrap" not in launchd.verbs()  # the old state goes before the new watcher can write one
        removed.append(path)

    firewall.reload_watcher(launchd, remove, slept.append)
    assert launchd.job == "running"
    assert removed == [firewall.STATE_PATH]
    verbs = launchd.verbs()
    assert verbs[:5] == ["bootout", "print", "print", "print", "print"]  # three times still there, then gone
    assert verbs.count("bootstrap") == 2
    # the attempt that did not stick is unloaded again (launchd already forgot it) before the next bootstrap
    assert verbs[5:] == [
        "bootstrap",
        *["print"] * firewall.START_POLLS,
        "bootout",
        "print",
        "bootstrap",
        "print",
        "print",
        "print",
    ]
    assert set(slept) == {firewall.POLL_SECONDS}
    assert len(slept) == 3 + (firewall.START_POLLS - 1) + 2


def test_reload_unloads_again_after_a_failed_bootstrap() -> None:
    """A bootstrap that fails (exit code) is not trusted: the job is unloaded and waited for before the next attempt."""
    launchd = Launchd(loaded=False)
    failures = [1]

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if tuple(argv) == (LAUNCHCTL, "bootstrap", "system", PLIST) and failures:
            failures.pop()
            return subprocess.CompletedProcess(list(argv), 5, "Bootstrap failed: 5: Input/output error\n", "")
        return launchd(argv, timeout)

    firewall.reload_watcher(run, lambda _path: None, lambda _s: None)
    assert launchd.job == "running"
    assert launchd.verbs() == ["bootout", "print", "bootout", "print", "bootstrap", "print"]


def test_reload_waits_through_a_print_that_fails() -> None:
    """Only launchd's "could not find service" (113) means the job is gone; a `print` that fails otherwise (a
    timeout) is no reason to bootstrap while the old watcher may still end its round."""
    launchd = Launchd(ending=1)
    failed = [1]

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if tuple(argv) == (LAUNCHCTL, "print", JOB) and failed:
            failed.pop()
            return subprocess.CompletedProcess(list(argv), 1, "", "")
        return launchd(argv, timeout)

    firewall.reload_watcher(run, lambda _path: None, lambda _s: None)
    assert launchd.verbs()[:4] == ["bootout", "print", "print", "bootstrap"]
    assert launchd.job == "running"


def test_reload_fails_when_a_watcher_that_never_ran_does_not_go() -> None:
    launchd = Launchd(loaded=False, never_runs=True, ending=firewall.UNLOAD_POLLS + 5)
    with pytest.raises(RunnerError) as caught:
        firewall.reload_watcher(launchd, lambda _path: None, lambda _s: None)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", "watcher_not_unloaded")
    assert launchd.verbs().count("bootstrap") == 1


def test_the_old_plan_left_no_watcher_where_the_reload_recovers() -> None:
    """The plan before HOT-57 (`bootout`, at once `bootstrap`, exit codes only) against the same double: its
    bootstrap failed while the old watcher was still ending, and `bootout` may fail; nothing waited or checked.
    The double then holds no job at all - what the device showed after the update."""
    launchd = Launchd(ending=1)
    launchd((LAUNCHCTL, "bootout", JOB), 30.0)
    failed = launchd((LAUNCHCTL, "bootstrap", "system", PLIST), 30.0)
    assert (failed.returncode, failed.stdout) == (5, "Bootstrap failed: 5: Input/output error\n")
    assert launchd((LAUNCHCTL, "print", JOB), 30.0).returncode == 0  # still ending
    assert launchd((LAUNCHCTL, "print", JOB), 30.0).returncode == 113  # gone: no watcher, nothing loaded
    firewall.reload_watcher(launchd, lambda _path: None, lambda _s: None)
    assert firewall.watcher_daemon(launchd) == "running"


def test_reload_fails_when_the_old_watcher_does_not_go() -> None:
    launchd = Launchd(ending=firewall.UNLOAD_POLLS + 5)
    removed: list[str] = []
    with pytest.raises(RunnerError) as caught:
        firewall.reload_watcher(launchd, removed.append, lambda _s: None)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", "watcher_not_unloaded")
    assert "bootstrap" not in launchd.verbs()
    assert removed == []


@pytest.mark.parametrize("launchd", [Launchd(loaded=False, never_runs=True), Launchd(loaded=False, lost=99)])
def test_reload_fails_when_the_watcher_never_runs(launchd: Launchd) -> None:
    with pytest.raises(RunnerError) as caught:
        firewall.reload_watcher(launchd, lambda _path: None, lambda _s: None)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", "watcher_not_running")
    assert launchd.verbs().count("bootstrap") == firewall.BOOTSTRAP_ATTEMPTS


def test_watcher_daemon_reads_launchd() -> None:
    assert firewall.watcher_daemon(Launchd()) == "running"
    assert firewall.watcher_daemon(Launchd(loaded=False)) == "absent"
    assert firewall.watcher_daemon(FakeRun({(LAUNCHCTL, "print", JOB): (0, "{\n}\n")})) == "unknown"
    assert firewall.watcher_daemon(FakeRun({(LAUNCHCTL, "print", JOB): (1, "\tstate = running\n")})) == "unknown"
    assert firewall.watcher_daemon(FakeRun({(LAUNCHCTL, "print", JOB): (113, NOT_FOUND)})) == "absent"


def test_the_watcher_lock_is_exclusive(tmp_path: Path) -> None:
    path = str(tmp_path / "lock")
    with firewall.watcher_lock(path):
        other = os.open(path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(other)
    other = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again
    finally:
        os.close(other)
    assert firewall.LOCK_PATH == "/var/run/agent.workvm.lock"


# -- verify, the state file (HOT-57) -----------------------------------------------------------------------------


def test_verify_waits_for_the_new_watcher_and_returns_the_status() -> None:
    states = iter([None, None, "ok utun4"])
    slept: list[float] = []
    status = firewall.verify(FakeRun(healthy()), lambda: next(states), SLOTS, 500, slept.append)
    assert (status.problems, status.egress) == ((), EGRESS)
    assert slept == [firewall.POLL_SECONDS] * 2


@pytest.mark.parametrize(
    ("state", "anchor", "reason"),
    [
        (None, LIVE_ANCHOR, "watcher_down"),
        ("unhooked", LIVE_ANCHOR, "watcher_unhooked"),
        ("ok utun4", live_anchor().replace("user = 602", "user = 603"), "anchor_mismatch"),
        ("ok -", "", "anchor_missing"),
    ],
)
def test_verify_ends_with_the_reason(state: str | None, anchor: str, reason: str) -> None:
    answers = {**healthy(), ("/sbin/pfctl", "-a", ANCHOR, "-sr"): (0, anchor)}
    slept: list[float] = []
    with pytest.raises(RunnerError) as caught:
        firewall.verify(FakeRun(answers), lambda: state, SLOTS, 500, slept.append)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", reason)
    assert len(slept) == firewall.VERIFY_POLLS - 1


@pytest.mark.parametrize(
    ("state", "problem"),
    [
        ("ok utun4", None),
        ("ok -", None),
        (None, "watcher_down"),
        ("unhooked", "watcher_unhooked"),
        ("unordered", "watcher_unordered"),
        ("", "watcher_state"),
        ("garbage", "watcher_state"),
    ],
)
def test_state_problem(state: str | None, problem: str | None) -> None:
    assert firewall.state_problem(state) == problem


def test_read_state_takes_only_a_fresh_file(tmp_path: Path) -> None:
    """A state file older than `STATE_FRESH_SECONDS` belongs to a watcher that no longer rewrites it (killed without
    its trap): it counts as no state, like a missing or unreadable file (HOT-57)."""
    path = tmp_path / "state"
    path.write_text("ok utun4\n")
    written = path.stat().st_mtime
    assert firewall.read_state(str(path), lambda: written + 1) == "ok utun4"
    assert firewall.read_state(str(path), lambda: written + firewall.STATE_FRESH_SECONDS + 1) is None
    assert firewall.read_state(str(tmp_path / "missing")) is None
    assert firewall.read_state(str(tmp_path)) is None  # a directory
    path.write_bytes(b"\xff\xfe")
    assert firewall.read_state(str(path), lambda: written) is None


# -- retired slot accounts (HOT-57) ------------------------------------------------------------------------------


def test_render_blocks_retired_accounts_entirely() -> None:
    text = firewall.render(SLOTS, EGRESS, 500, retired=[640, 620])
    lines = text.splitlines()[: -(GUARD_RULES + 2)]  # the guard (two comment lines and its rules) comes last
    assert lines[-4:] == [
        "# retired slot account",
        "block return out quick user 620",
        "# retired slot account",
        "block return out quick user 640",
    ]
    up = firewall.render_up_template(SLOTS, 500, [620])
    assert up.index("block return out quick user 620\n") < up.index("user unknown")
    assert firewall.render(SLOTS, EGRESS, 500) == rendered()  # without retired accounts unchanged


@pytest.mark.parametrize(
    "retired", [[601], [620, 620], [100], [2**31 + 1], list(range(700, 700 + firewall.MAX_SLOTS + 1))]
)
def test_render_refuses_bad_retired_accounts(retired: list[int]) -> None:
    with pytest.raises(RunnerError) as caught:
        firewall.render(SLOTS, None, 500, retired)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_invalid", "retired")


def test_check_accepts_the_block_rules_of_retired_accounts_only() -> None:
    """A block-all rule of an account that is not a slot only takes traffic away, so `check` needs no list of the
    retired accounts; any other extra rule is still a mismatch."""
    answers = healthy()
    answers[firewall.READ_COMMANDS[1]] = (0, LIVE_ANCHOR + "block return out quick all user = 620\n")
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ()
    for extra in (
        "block return out quick all\n",
        "pass out quick all user = 620\n",
        "block return out quick all user = 601\n",
    ):
        answers[firewall.READ_COMMANDS[1]] = (0, LIVE_ANCHOR + extra)
        assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ("anchor_mismatch",), extra


def test_verify_requires_the_block_rules_of_the_retired_accounts() -> None:
    """The install's own check compares the retired accounts' block rules too (`check(retired=...)`)."""
    answers = healthy()
    with_rule = LIVE_ANCHOR + "block return out quick all user = 620\n"
    answers[firewall.READ_COMMANDS[1]] = (0, with_rule)
    status = firewall.verify(FakeRun(answers), lambda: "ok utun4", SLOTS, 500, lambda _s: None, retired=[620])
    assert status.problems == ()
    answers[firewall.READ_COMMANDS[1]] = (0, LIVE_ANCHOR)
    with pytest.raises(RunnerError) as caught:
        firewall.verify(FakeRun(answers), lambda: "ok utun4", SLOTS, 500, lambda _s: None, retired=[620])
    assert caught.value.name == "anchor_mismatch"


def test_retired_uids_reads_the_install_anchor_file() -> None:
    assert firewall.retired_uids(firewall.render(SLOTS, None, 500, retired=[640, 620])) == {620, 640}
    assert firewall.retired_uids(rendered(None)) == frozenset()
    assert firewall.retired_uids("# retired slot account\npass out all\nblock return out quick user 650\n") == set()


def test_install_plan_passes_the_retired_accounts_to_every_anchor_file() -> None:
    plan = firewall.install_plan(SLOTS, 500, retired=[620])
    for step in (plan[0], plan[2], plan[4]):
        assert "block return out quick user 620\n" in step.content
        assert step.content.count(" user unknown") == GUARD_RULES


def test_apply_uninstall_removes_files_and_the_legacy_lines() -> None:
    files = Files('anchor "agent.workvm"\npass in all\n')
    files.content["/etc/pf.anchors/agent.workvm"] = "x"
    run = FakeRun({("/sbin/pfctl", "-a", ANCHOR, "-F", "all"): (1, ""), (LAUNCHCTL, "print", JOB): (113, NOT_FOUND)})
    firewall.apply(firewall.uninstall_plan(), run, files.write, files.read, files.remove)
    assert files.content == {"/etc/pf.conf": "pass in all\n"}
    assert files.writes == [("/etc/pf.conf", 0o644)]
    assert len(files.removed) == 7
    files.writes.clear()
    firewall.apply([InstallStep("unpatch", "/etc/pf.conf")], run, files.write, files.read, files.remove)
    assert files.writes == []


def test_apply_uninstall_stops_while_the_watcher_does_not_go() -> None:
    """The anchor is flushed only once launchd forgot the watcher: one still ending its round could load it again."""
    files = Files("")
    run = FakeRun({})  # `print` keeps answering without a state: never gone
    with pytest.raises(RunnerError) as caught:
        firewall.apply(firewall.uninstall_plan(), run, files.write, files.read, files.remove, sleep=lambda _s: None)
    assert caught.value.name == "watcher_not_unloaded"
    assert not any(argv[:2] == ("/sbin/pfctl", "-a") for argv, _ in run.calls)
    assert files.removed == []


def test_apply_stops_at_a_failing_check() -> None:
    files = Files("")
    run = FakeRun({("/sbin/pfctl", "-a", ANCHOR, "-n", "-f", "/etc/pf.anchors/agent.workvm"): (1, "")})
    with pytest.raises(RunnerError) as caught:
        firewall.apply(firewall.install_plan(SLOTS, 500), run, files.write, files.read, files.remove)
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", "pfctl")
    assert files.writes == [("/etc/pf.anchors/agent.workvm", 0o644)]


def test_check_matches_pfctl_protocol_names() -> None:
    assert firewall.egress_of(LIVE_ANCHOR) == EGRESS
    live = LIVE_ANCHOR.replace("port = smtp", "port = 25")
    answers = healthy()
    answers[firewall.READ_COMMANDS[1]] = (0, live)
    assert firewall.check(FakeRun(answers), SLOTS, 500).problems == ()


# -- unattributed guard (spec 13 section 6.6) -------------------------------------------------------------------
#
# A model of how pf decides an outbound packet with the rendered anchor: the first `quick` rule that matches decides;
# a packet no rule of the anchor matches goes on to the client's anchor, which passes the loopback and the private
# networks (`none` below: the documented leak of the per-account filter). `uid=None` is a packet whose socket lookup
# found no socket: pf's `user unknown`. The model reads the rendered text itself, so it tests what is installed.

BLOCKED_NETS = [ipaddress.ip_network(entry) for entry in (*firewall.BLOCKED_V4, *firewall.BLOCKED_V6)]
LOOPBACK = str(ipaddress.IPv4Address(bytes((127, 0, 0, 1))))
SITE = str(ipaddress.IPv4Address(bytes((192, 168, 1, 20))))  # the host's own LAN address: delivered over lo0
LAN = str(ipaddress.IPv4Address(bytes((192, 168, 1, 1))))
PRIVATE_ROUTE = str(ipaddress.IPv4Address(bytes((10, 20, 0, 5))))  # a private route the client may carry
PUBLIC = firewall.resolvers()[0]
LOOPBACK6 = "::1"


@dataclasses.dataclass(frozen=True)
class Packet:
    iface: str
    dst: str
    dport: int
    uid: int | None
    proto: str = "tcp"
    syn: bool = True
    """SYN without ACK: the packet that opens a TCP connection (False: a reply, an ACK or a RST of the kernel)."""
    src: str = LOOPBACK
    sport: int = 50000


def _value(tokens: list[str], key: str, offset: int = 1) -> str:
    return tokens[tokens.index(key) + offset]


def _interface_matches(tokens: list[str], packet: Packet) -> bool:
    if "on" not in tokens:
        return True
    negated = _value(tokens, "on") == "!"
    return (packet.iface == _value(tokens, "on", 2 if negated else 1)) != negated


def _proto_matches(tokens: list[str], packet: Packet) -> bool:
    if "proto" not in tokens:
        return True
    start = tokens.index("proto") + 1
    protos = tokens[start + 1 : tokens.index("}", start)] if tokens[start] == "{" else [tokens[start]]
    return packet.proto in protos


def _hosts_match(tokens: list[str], packet: Packet) -> bool:
    if "from" not in tokens:
        return True
    if _value(tokens, "from") not in ("any", packet.src):
        return False
    if _value(tokens, "from", 2) == "port" and int(_value(tokens, "from", 3)) != packet.sport:
        return False
    target = _value(tokens, "to")
    if target == f"<{firewall.TABLE}>":
        if not any(ipaddress.ip_address(packet.dst) in net for net in BLOCKED_NETS):
            return False
    elif target not in ("any", packet.dst):
        return False
    rest = tokens[tokens.index("to") + 2 :]
    return not (rest[:1] == ["port"] and int(rest[1]) != packet.dport)


def _user_matches(tokens: list[str], packet: Packet) -> bool:
    if "user" not in tokens:
        return True
    user = _value(tokens, "user")
    return packet.uid is None if user == "unknown" else packet.uid == int(user)


def _matches(tokens: list[str], packet: Packet) -> bool:
    assert "out" in tokens[1:3] and "quick" in tokens[2:4]  # noqa: PT018 - every rule of the anchor is `out quick`
    return (
        _interface_matches(tokens, packet)
        and _proto_matches(tokens, packet)
        and _hosts_match(tokens, packet)
        and _user_matches(tokens, packet)
        and not ("flags" in tokens and not (packet.proto == "tcp" and packet.syn))
    )


def decide(anchor: str, packet: Packet) -> str:
    """`pass`, `drop`, `return` (block return) or `none` (no rule of the anchor matched)."""
    for line in firewall._logical_lines(anchor):
        tokens = line.replace("{", " { ").replace("}", " } ").split()
        if tokens[0] not in ("pass", "block") or not _matches(tokens, packet):
            continue
        if tokens[0] == "pass":
            return "pass"
        return "return" if "return" in tokens else "drop"
    return "none"


GUARD_RULES = 4


def without_guard(text: str) -> str:
    """A rendered anchor without the guard: what an installation before it rendered (its slot rules are unchanged)."""
    kept = [line for line in text.splitlines() if "user unknown" not in line and "guard" not in line]
    return "\n".join(kept) + "\n"


def watcher_loads(egress: str) -> str:
    """What the watcher loads for `egress`: the up template with the placeholder replaced (its `sed`)."""
    return firewall.render_up_template(SLOTS, 500).replace(firewall.EGRESS_TOKEN, egress)


def test_without_the_guard_the_documented_leak_stays() -> None:
    """The per-account filter alone (an installation before the guard): a slot packet pf attributes is refused, the
    same packet unattributed matches no rule of the anchor and goes on to the client's anchor (spec 13 section 6.6)."""
    anchor = without_guard(rendered())
    assert decide(anchor, Packet("lo0", LOOPBACK, 22, 601)) == "return"
    assert decide(anchor, Packet("lo0", LOOPBACK, 22, None)) == "none"
    assert decide(anchor, Packet("lo0", SITE, 22, None)) == "none"
    assert decide(anchor, Packet("en0", PUBLIC, 443, None)) == "none"


@pytest.mark.parametrize(
    "packet",
    [
        Packet("lo0", LOOPBACK, 22, None),
        Packet("lo0", SITE, 22, None),
        Packet("lo0", LOOPBACK6, 22, None, src=LOOPBACK6),
        Packet("lo0", LOOPBACK, 53, None, proto="udp"),
        Packet("en0", LAN, 80, None),
        Packet("en0", LAN, 5353, None, proto="udp"),
        Packet("en0", PUBLIC, 443, None),
        Packet("en0", PUBLIC, 53, None, proto="udp"),
        Packet(EGRESS, PRIVATE_ROUTE, 22, None),
        Packet(EGRESS, LAN, 53, None, proto="udp"),
        Packet("bridge100", PUBLIC, 443, None),
    ],
    ids=lambda p: f"{p.iface}-{p.proto}-{p.dst}-{p.dport}",
)
def test_the_guard_drops_every_unattributed_new_connection_to_the_host_the_lan_and_off_the_tunnel(
    packet: Packet,
) -> None:
    assert decide(rendered(), packet) == "drop"


def test_the_guard_keeps_the_approved_internet_through_the_tunnel() -> None:
    anchor = rendered()
    assert decide(anchor, Packet(EGRESS, PUBLIC, 443, None)) == "none"
    assert decide(anchor, Packet(EGRESS, PUBLIC, 53, None, proto="udp")) == "none"
    assert decide(anchor, Packet(EGRESS, PUBLIC, 443, 601)) == "pass"
    assert decide(anchor, Packet(EGRESS, PUBLIC, 25, 601)) == "return"
    assert decide(anchor, Packet(EGRESS, PRIVATE_ROUTE, 443, 601)) == "return"


def test_the_guard_leaves_control_traffic_and_other_accounts_alone() -> None:
    """The runner's own connections (attributed to its account) and the slots' pinned SSH path decide as before;
    replies and RSTs (no SYN) of unattributed sockets are not touched; an unattributed SYN of a control connection is
    dropped, not refused, so its sender sends it again and the retry is looked up again."""
    anchor = rendered()
    runner = 501
    assert decide(anchor, Packet("lo0", LOOPBACK, 47200, runner)) == "none"
    assert decide(anchor, Packet("en0", PUBLIC, 443, runner)) == "none"
    assert decide(anchor, Packet("en0", LAN, 22, runner)) == "none"
    assert decide(anchor, Packet("lo0", LOOPBACK, 47200, 601)) == "pass"
    assert decide(anchor, Packet("lo0", LOOPBACK, 50000, 601, syn=False, sport=47200)) == "pass"
    assert decide(anchor, Packet("lo0", LOOPBACK, 47201, 601)) == "return"
    for iface in ("lo0", "en0", EGRESS):
        assert decide(anchor, Packet(iface, LOOPBACK, 22, None, syn=False)) == "none"
    assert decide(anchor, Packet("lo0", LOOPBACK, 47200, None)) == "drop"
    assert decide(anchor, Packet("lo0", LOOPBACK, 47200, runner)) == "none"  # the retry, attributed


def test_the_guard_holds_through_every_tunnel_transition() -> None:
    """Connected on utun4; the client drops (routes back on en0) before the watcher reacts; the watcher loads the
    fail-closed anchor; the client comes back on another interface before the watcher reloads; the watcher loads it."""
    up4 = watcher_loads("utun4")
    assert up4 == rendered("utun4")
    assert decide(up4, Packet("utun4", PUBLIC, 443, None)) == "none"
    assert decide(up4, Packet("en0", PUBLIC, 443, None)) == "drop"
    assert decide(up4, Packet("en0", PUBLIC, 443, 601)) == "return"
    down = rendered(None)
    for iface in ("en0", "utun4", "lo0"):
        assert decide(down, Packet(iface, PUBLIC, 443, None)) == "drop"
        assert decide(down, Packet(iface, PUBLIC, 53, None, proto="udp")) == "drop"
        assert decide(down, Packet(iface, PUBLIC, 443, 601)) == "return"
    assert decide(up4, Packet("utun7", PUBLIC, 443, None)) == "drop"
    assert decide(up4, Packet("utun7", PUBLIC, 443, 601)) == "return"
    up7 = watcher_loads("utun7")
    assert decide(up7, Packet("utun7", PUBLIC, 443, None)) == "none"
    assert decide(up7, Packet("utun7", PUBLIC, 443, 601)) == "pass"
    assert decide(up7, Packet("utun4", PUBLIC, 443, None)) == "drop"


def test_the_guard_needs_no_slot_uid() -> None:
    """Without any readable slot account the guard still holds: its rules name no account."""
    anchor = firewall.render([], None, 500)
    assert decide(anchor, Packet("lo0", LOOPBACK, 22, None)) == "drop"
    assert decide(anchor, Packet("lo0", LOOPBACK, 22, 601)) == "none"


def test_every_rendering_ends_with_the_guard() -> None:
    text = rendered()
    assert text.splitlines()[1] == (
        "# Egress: internet only on utun4. Every rule names a slot account except the unattributed guard at the end."
    )
    assert text.splitlines()[-6:] == [
        "# unattributed guard (spec 13 section 6.6), the same on every device",
        "# packets pf attributes to no account: none to the host, the LAN or a special range, none off the tunnel",
        "block drop out quick proto tcp from any to <workvm_blocked> flags S/SA user unknown",
        "block drop out quick proto udp from any to <workvm_blocked> user unknown",
        "block drop out quick on ! utun4 proto tcp from any to any flags S/SA user unknown",
        "block drop out quick on ! utun4 proto udp from any to any user unknown",
    ]
    assert rendered(None).splitlines()[-2:] == [
        "block drop out quick proto tcp from any to any flags S/SA user unknown",
        "block drop out quick proto udp from any to any user unknown",
    ]
    retired = firewall.render(SLOTS, None, 500, [700])
    assert retired.index("block return out quick user 700") < retired.index("user unknown")
    assert firewall.render_up_template(SLOTS, 500).count(" user unknown") == GUARD_RULES


def check_live(live: str) -> tuple[str, ...]:
    answers = healthy()
    answers[firewall.READ_COMMANDS[1]] = (0, live)
    return firewall.check(FakeRun(answers), SLOTS, 500).problems


@pytest.mark.parametrize("egress", [EGRESS, None])
def test_check_refuses_the_anchor_of_an_installation_before_the_guard(egress: str | None) -> None:
    """Upgrade: the new runner checks before `workvm install` loaded the new anchor; the old anchor lacks the guard and
    is `anchor_mismatch` - no new work VM starts, running ones are torn down - until the install loads it."""
    assert check_live(live_slots(egress)) == ("anchor_mismatch",)
    assert check_live(live_anchor(egress)) == ()
    with pytest.raises(RunnerError) as caught:
        firewall.verify(
            FakeRun({**healthy(), firewall.READ_COMMANDS[1]: (0, live_slots(egress))}),
            lambda: "ok utun4",
            SLOTS,
            500,
            lambda _s: None,
        )
    assert (caught.value.code, caught.value.name) == ("workvm_firewall_install", "anchor_mismatch")


def test_check_refuses_a_partial_guard() -> None:
    for rule in live_guard().splitlines():
        assert check_live(LIVE_ANCHOR.replace(rule + "\n", "")) == ("anchor_mismatch",)


def test_check_finds_a_guard_bound_to_another_tunnel() -> None:
    """The guard's `on ! utunN` is compared with its interface: a guard left for an older tunnel does not pass."""
    assert check_live(live_slots() + live_guard("utun9")) == ("anchor_mismatch",)


def optimized_down() -> str:
    """The fail-closed anchor as pfctl loads it after its ruleset optimizer (`pfctl -nv` on the devices): each slot's
    lo0, table and port 25 blocks and the guard's two table blocks are gone, covered by the later blocks."""
    rules = [
        line
        for uid, port in ((601, 47200), (602, 47201))
        for line in live_rules(uid, port, None)
        if line.startswith("pass") or line == f"block return out quick all user = {uid}"
    ]
    rules += [
        "block drop out quick proto tcp all user = unknown flags S/SA",
        "block drop out quick proto udp all user = unknown",
    ]
    return "\n".join(rules) + "\n"


def test_check_accepts_the_optimized_fail_closed_anchor() -> None:
    live = optimized_down()
    assert live.count("user = unknown") == 2
    assert check_live(live) == ()
    assert check_live(live_anchor(None)) == ()  # the unoptimized text as well (a pfctl without the optimizer)
    status = firewall.verify(
        FakeRun({**healthy(), firewall.READ_COMMANDS[1]: (0, live)}), lambda: "ok -", SLOTS, 500, lambda _s: None
    )
    assert status == firewall.Status((), None)


@pytest.mark.parametrize(
    "drop",
    [
        "block return out quick all user = 601",
        "block drop out quick proto tcp all user = unknown flags S/SA",
        "block drop out quick proto udp all user = unknown",
        "pass out quick on lo0 inet proto tcp from 127.0.0.1 port = 47200 to 127.0.0.1 user = 601 no state",
    ],
)
def test_check_rejects_an_omission_from_the_optimized_fail_closed_anchor(drop: str) -> None:
    live = optimized_down().replace(drop + "\n", "")
    assert live != optimized_down()
    assert check_live(live) == ("anchor_mismatch",)


def test_check_rejects_the_guard_with_only_its_table_rules_fail_closed() -> None:
    """The table rules are redundant only beside the rules for every interface: alone they do not stand for them."""
    live = optimized_down().replace(
        "block drop out quick proto tcp all user = unknown flags S/SA\n"
        "block drop out quick proto udp all user = unknown\n",
        "block drop out quick proto tcp from any to <workvm_blocked> user = unknown flags S/SA\n"
        "block drop out quick proto udp from any to <workvm_blocked> user = unknown\n",
    )
    assert check_live(live) == ("anchor_mismatch",)


@pytest.mark.parametrize(
    "drop",
    [
        "block drop out quick proto tcp from any to <workvm_blocked> user = unknown flags S/SA",
        "block drop out quick proto udp from any to <workvm_blocked> user = unknown",
        "block return out quick on lo0 proto tcp all user = 601",
        "block return out quick proto udp from any to <workvm_blocked> user = 602",
        "block return out quick proto tcp from any to any port = smtp user = 601",
    ],
)
def test_check_rejects_an_omission_from_the_tunnel_anchor(drop: str) -> None:
    """With the tunnel the pass rule ends the run of blocks and the guard's `on ! utunN` covers no table rule: nothing
    is redundant, every rule must be loaded."""
    assert drop + "\n" in LIVE_ANCHOR
    assert check_live(LIVE_ANCHOR) == ()
    assert check_live(LIVE_ANCHOR.replace(drop + "\n", "")) == ("anchor_mismatch",)


@pytest.mark.parametrize(
    ("rule", "changed"),
    [
        (
            "block drop out quick proto tcp all user = unknown flags S/SA",
            "block drop in quick proto tcp all user = unknown flags S/SA",
        ),
        ("block drop out quick proto udp all user = unknown", "block drop out proto udp all user = unknown"),
        (
            "block drop out quick proto tcp all user = unknown flags S/SA",
            "block drop out quick proto tcp all user = unknown",
        ),
        (
            "block drop out quick proto tcp all user = unknown flags S/SA",
            "block drop out quick proto tcp all user = unknown flags S/SAFR",
        ),
        ("block return out quick all user = 601", "block return out all user = 601"),
        ("block return out quick all user = 602", "block return in quick all user = 602"),
    ],
)
def test_check_compares_direction_quick_and_the_guards_syn_flags(rule: str, changed: str) -> None:
    """Direction, `quick` and the guard's SYN match (without it the guard would also drop replies and RSTs)."""
    live = optimized_down()
    assert rule + "\n" in live
    assert check_live(live.replace(rule + "\n", changed + "\n")) == ("anchor_mismatch",)


def test_check_compares_direction_and_quick_of_the_tunnel_guard() -> None:
    rule = "block drop out quick on ! utun4 proto tcp all user = unknown flags S/SA"
    for changed in (rule.replace(" out ", " in "), rule.replace(" quick", ""), rule.replace(" flags S/SA", "")):
        assert check_live(LIVE_ANCHOR.replace(rule, changed)) == ("anchor_mismatch",)


def test_redundant_names_exactly_what_the_optimizer_may_leave_out() -> None:
    left_out = firewall._redundant(firewall._rule_signatures(rendered(None)))
    assert sum(left_out.values()) == 2 * 5 + 2  # per slot: lo0 tcp and udp, table tcp and udp, port 25; the guard: 2
    assert {sig[5] for sig in left_out} == {"601", "602", "unknown"}
    assert all(sig[0] == "block" for sig in left_out)
    assert ("block", "", "", "tcp", "", "unknown", "workvm_blocked", "out", "quick", "S/SA") in left_out
    assert firewall._redundant(firewall._rule_signatures(rendered())) == collections.Counter()


def test_signatures_carry_direction_quick_and_the_flags_of_block_rules_only() -> None:
    assert firewall._signatures("block drop out quick proto tcp all user = unknown flags S/SA") == [
        ("block", "", "", "tcp", "", "unknown", "", "out", "quick", "S/SA")
    ]
    pass_rule = "pass out quick on utun4 proto tcp all user = 601 flags S/SA keep state"
    assert firewall._signatures(pass_rule)[0][7:] == ("out", "quick", "")
    assert firewall._signatures("block return in user 601")[0][7:] == ("in", "", "")


def test_interface_reads_a_negation() -> None:
    assert firewall._interface(["block", "out", "on", "!", "utun4"]) == "!utun4"
    assert firewall._interface(["block", "out", "on", "!"]) == "!"
    assert firewall._interface(["block", "out", "on", "lo0"]) == "lo0"
    assert firewall._interface(["block", "out"]) == ""


def test_install_plan_checks_every_guarded_file_before_it_loads() -> None:
    plan = firewall.install_plan(SLOTS, 500)
    written = {step.path: step.content for step in plan if step.action == "write"}
    for path in (firewall.ANCHOR_PATH, firewall.ANCHOR_SAMPLE_PATH, firewall.ANCHOR_UP_PATH):
        assert written[path].count(" user unknown") == GUARD_RULES
    assert written[firewall.ANCHOR_SAMPLE_PATH] == rendered(firewall.SAMPLE_INTERFACE)
    checks = [index for index, step in enumerate(plan) if step.action == "run" and "-n" in step.argv]
    load = plan.index(InstallStep("run", argv=(firewall.PFCTL, "-a", ANCHOR, "-f", firewall.ANCHOR_PATH)))
    assert len(checks) == 2
    assert max(checks) < load


def test_watcher_loads_the_guard_on_the_tunnel_and_fail_closed(tmp_path: Path) -> None:
    """The watcher needs no change for the guard: it loads the template with the tunnel in `on ! utunN` and the
    fail-closed file (guard on every interface) when the client is down."""
    log = run_watcher(
        tmp_path,
        [CONNECTED, "Status update: Disconnected", CONNECTED],
        ["utun4", "", "utun7"],
        rounds=3,
        log_guard=True,
    )
    assert [line for line in log.splitlines() if line.startswith(("pfctl -q", "  guard"))] == [
        f"pfctl -q -a {ANCHOR} -f -",
        "  guard: block drop out quick on ! utun4 proto tcp from any to any flags S/SA user unknown",
        "  guard: block drop out quick on ! utun4 proto udp from any to any user unknown",
        f"pfctl -q -a {ANCHOR} -f {tmp_path}/down",
        f"pfctl -q -a {ANCHOR} -f -",
        "  guard: block drop out quick on ! utun7 proto tcp from any to any flags S/SA user unknown",
        "  guard: block drop out quick on ! utun7 proto udp from any to any user unknown",
    ]
    assert (tmp_path / "down").read_text() == rendered(None)
    assert (tmp_path / "state.seen").read_text() == "ok utun7\n"
