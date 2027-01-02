"""U-HUB-device (ADR-060 decision 6): the `Agent-Features` header of the live channel (agent_hub.device.features):
parsing, recording on connect (replaced, never merged) and the devices that lack a feature."""

from __future__ import annotations

import pytest

from agent_hub.device import features
from agent_hub.stream import presence
from agent_platform.devicereq import OWN_WORDS
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.conftest import CURRENT_RUNNER_FEATURES, HubHarness
from tests.platform.hub.kept import history


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ()),
        ("", ()),
        ("log.admit", ("log.admit",)),
        (" log.admit , beta_1,log.admit ", ("beta_1", "log.admit")),
        ("Log.Admit,-x,.y,a b,é", ()),
        ("a" * 32 + "," + "b" * 33, ("a" * 32,)),
        (
            ",".join(f"f{i:02d}" for i in range(features.MAX_FEATURES + 8)),
            tuple(f"f{i:02d}" for i in range(features.MAX_FEATURES)),
        ),
    ],
)
def test_parse_features(value: str | None, expected: tuple[str, ...]) -> None:
    assert features.parse_features(value) == expected


FULL = (
    *runner_ws.FEATURES,
    runner_ws.DEVICE_FLOW,
    runner_ws.OAUTH_APP,
    runner_ws.OPERATOR_GITHUB,
    runner_ws.PROGRAM_LOGIN,
    *runner_ws.RELAY_FEATURES,
    *runner_ws.CENTRAL_FEATURES,
    *runner_ws.RUNTIME_FEATURES.values(),
    "central.builds",
    "central.builds.socket",
)
"""The largest valid announcement of a runner of this release: a central executor with every GitHub way, the
relay, both attested programs and the second program's login, on a host with work VMs. The tests count it and name no
figure of their own, so a further feature needs a change here only when it sorts into `LAST` or the bound has no room
for it."""


def test_every_token_of_a_fully_configured_runner_fits() -> None:
    """None of the tokens of the largest announcement is cut off by the bound, and the bound has room left."""
    assert len(set(FULL)) == len(FULL) < features.MAX_FEATURES
    assert features.parse_features(",".join(FULL)) == tuple(sorted(FULL))
    assert {features.RUN_PLACED, runner_ws.PLACED_CHECK, features.ADMIN_PRIVATE} <= set(FULL)
    assert {features.REVIEW_ENDED, features.RELEASE_REVIEW, features.PROGRAM_RECORDS} <= set(FULL)
    assert features.PERSON_ACT in FULL  # ADR-3726
    assert features.CHILD_REFUSAL in FULL  # ADR-4487
    assert features.LOG_AGENT_ACCESS in runner_ws.FEATURES  # ADR-4880
    assert features.LOG_AGENT_CHAIN in runner_ws.FEATURES  # ADR-5003
    assert features.IDLE_LIVE in runner_ws.FEATURES  # ADR-4588 as amended 2026-12-31
    assert features.RERUN_HEAVY in FULL  # RERUN-HEAVY
    assert features.HOLD_FILES in runner_ws.FEATURES  # ADR-4767
    assert features.CHECKS_UNREAD in runner_ws.FEATURES  # ADR-695 as amended 2027-01-01
    assert features.PROGRAM_SESSIONS in FULL  # ADR-544
    assert features.PROGRAM_PERSONAL in FULL  # ADR-1882 as amended 2026-12-27
    assert features.OWN_RECORDS in FULL  # ADR-1882 as amended 2026-12-28
    assert features.PROGRAM_OPTIONS in runner_ws.FEATURES  # ADR-1027 as amended 2026-12-27
    assert OWN_WORDS in runner_ws.FEATURES  # ADR-1882 as amended 2026-12-29, read by the clients
    assert {features.PROGRAM_RENEWAL, features.RENEWAL_FRESHNESS} <= set(runner_ws.CENTRAL_FEATURES)  # ADR-538 step P2
    # the same two in every request of the runner's hub client
    assert set(runner_ws.RENEWAL_FEATURES) == features.RENEWAL_ABILITIES
    assert runner_ws.RENEWAL_HEADER.lower() == features.RENEWAL_HEADER
    assert features.renewal_abilities(",".join(runner_ws.RENEWAL_FEATURES)) == features.RENEWAL_ABILITIES
    assert (features.renewal_abilities(None), features.renewal_abilities("log.admit")) == (None, frozenset())
    assert features.REVIEW_ONCE in runner_ws.FEATURES  # ADR-1145 as amended 2026-12-15
    assert features.PROGRAM_LOGIN == runner_ws.PROGRAM_LOGIN


LAST = (
    "subscriptions.parallel",
    features.TASK_MODEL,
    features.TELEGRAM,
    "terminal",
    "terminal.files",
    features.VM_CHOICE,
    features.VM_CPUS,
    "vnc",
    features.SELF_PULL,
    features.WORK_PLACED,
)
"""The last tokens of the largest announcement in the order of the hub, the last one cut first: what a hub that is still
on a smaller bound loses of a fully configured device until it is updated. Without `work.placed` it places no work VM
from or to it, without `wait.self_pull` it sends it every hint, without `vnc` it offers no screen of a login, without
`vm.cpus` and `vm.choice` no size and no choice of a VM, without the ones before no terminal, no Telegram channel, no
change of a task's model and no parallel subscriptions there."""


@pytest.mark.parametrize("bound", [48, 52, 56, 60, 64, 72, 80])
def test_a_hub_of_a_smaller_bound_cuts_only_the_last_tokens(monkeypatch: pytest.MonkeyPatch, bound: int) -> None:
    """Mixed versions: a hub still on an earlier `MAX_FEATURES` (released after or rolled back behind the runners; 52
    since ADR-1776, 56 since ML-20, 60 since `mac.refusal`, 64 since `log.capacity`, 72 before `subscriptions.own`, 80
    before `notice.checks_unread`, the two of the agents in the log and `github.person_act_agent`) refuses no longer
    announcement. It keeps the first sorted tokens and cuts the others, which end with `LAST`; an announcement within
    its bound stays whole."""
    ordered = tuple(sorted(FULL))
    monkeypatch.setattr(features, "MAX_FEATURES", bound)
    kept = features.parse_features(",".join(FULL))
    assert kept == ordered[:bound]
    cut = ordered[bound:]
    assert cut[-len(LAST) :] == LAST[max(0, len(LAST) - len(cut)) :]
    assert {features.LOG_CAPACITY, features.MAC_REFUSAL} <= set(kept)
    assert {features.PROGRAM_RENEWAL, features.RENEWAL_FRESHNESS} <= set(kept)
    # `hold.files` (ADR-4767), `log.agent_access` (ADR-4880), `github.person_act_agent` (ADR-4749) and `log.agent_chain`
    # (ADR-5003) sort before these two, `notice.checks_unread` (ADR-695) before the second: a hub of 48 cuts the first,
    # one of 56 or less the second; both hubs are older than the tokens they cut
    assert (features.PROGRAM_PERSONAL in kept) is (bound > 48)
    assert (features.PROGRAM_SESSIONS in kept) is (bound > 56)
    assert features.parse_features(",".join(FULL[:bound])) == tuple(sorted(FULL[:bound]))


def test_a_hub_of_64_cuts_only_the_placed_work_vms_of_an_announcement_of_one_token_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rollout of the bound of 72: the last tokens of the largest announcement, with as many further ones as make
    65. A hub of 64 cuts `work.placed` alone, so it places no work VM from or to the device until it is updated
    (contracts/changes/ML-18-ANNOUNCED.md); this hub keeps all of them."""
    last = sorted(FULL)[-65:]
    announced = (*last, *(f"further.{index}" for index in range(65 - len(last))))
    assert len(announced) == 65
    assert features.parse_features(",".join(announced)) == tuple(sorted(announced))
    monkeypatch.setattr(features, "MAX_FEATURES", 64)
    assert set(announced) - set(features.parse_features(",".join(announced))) == {features.WORK_PLACED}


def test_malformed_tokens_never_take_the_room_of_valid_ones() -> None:
    """Malformed, oversized, empty and repeated tokens around the largest announcement are dropped before the bound is
    applied, so every valid token stays."""
    junk = ["", " ", "Run.Placed", "-x", ".y", "a b", "é", "x" * 33, "run.placed", "run.placed ", *FULL[:10]]
    assert features.parse_features(",".join([*junk, *FULL, *junk])) == tuple(sorted(FULL))


def test_the_bound_takes_the_longest_valid_header_whole_and_cuts_only_beyond_it() -> None:
    """At the bound: 88 tokens of 32 characters (2,903 bytes of header value) are kept whole; an 89th valid token is
    cut, always the same one (the tokens are sorted first), never a token of a shorter list."""
    longest = [f"{i:02d}" + "x" * 30 for i in range(features.MAX_FEATURES)]
    header = ",".join(longest)
    assert (len(header), features.MAX_FEATURES) == (2903, 88)
    assert features.parse_features(header) == tuple(longest)
    extra = "zz" + "x" * 30
    assert features.parse_features(",".join([extra, *longest])) == tuple(longest)


def test_a_downgraded_runner_replaces_its_announcement_and_loses_the_placed_runs(hub: HubHarness) -> None:
    """A runner downgraded to a release without `run.placed` announces less: the hub replaces the stored list (never
    merges it), so the device no longer counts as one that takes placed runs."""
    device = hub.keys.device().principal.principal_id
    with hub.pool.connection() as connection:
        features.record_features(connection, device, features.parse_features(",".join(FULL)))
        assert features.announced(connection, device, features.RUN_PLACED)
        older = [token for token in FULL if token != features.RUN_PLACED]
        features.record_features(connection, device, features.parse_features(",".join(older)))
        assert not features.announced(connection, device, features.RUN_PLACED)
        stored = connection.execute("SELECT features FROM hub.device WHERE id = %s", (device,)).fetchone()
    assert stored is not None
    assert stored[0] == sorted(older)


def test_the_features_and_the_runner_version_are_read_together(hub: HubHarness) -> None:
    """`features_and_version` (ADR-1932, amendment of 2026-12-22 point 3): the announced features and the reported
    runner version of a device in one statement; a runner that named no version reads `None` (unknown, refused gate
    work), and a device the hub does not know reads no feature and `None`."""
    device = hub.keys.device().principal.principal_id
    with hub.pool.connection() as connection:
        features.record_features(connection, device, ["log.admit", features.READY_HUB])
        connection.execute("UPDATE hub.device SET runner_version = 7 WHERE id = %s", (device,))
        assert features.features_and_version(connection, device) == (
            frozenset({"log.admit", features.READY_HUB}),
            7,
        )
        connection.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", (device,))
        assert features.features_and_version(connection, device) == (
            frozenset({"log.admit", features.READY_HUB}),
            None,
        )
        unknown = "01a2a080-0000-7000-8000-000000000000"
        assert features.features_and_version(connection, unknown) == (frozenset(), None)


def test_the_full_announcement_of_a_runner_is_kept_whole() -> None:
    """Every token a fully set up runner announces (its `FEATURES` and the three GitHub ways) survives the parse, with
    room left: a token cut off would read as a missing feature (`409 peer_outdated`)."""
    announced = (*runner_ws.FEATURES, runner_ws.DEVICE_FLOW, runner_ws.OAUTH_APP, runner_ws.OPERATOR_GITHUB)
    assert len(set(announced)) == len(announced)
    assert features.parse_features(",".join(announced)) == tuple(sorted(announced))
    assert len(announced) < features.MAX_FEATURES
    assert features.TASK_MODEL in announced


def test_connect_records_the_announced_features(hub: HubHarness) -> None:
    first = hub.keys.device().principal.principal_id
    second = hub.keys.device().principal.principal_id
    assert first is not None
    assert second is not None
    window = hub.config.device_online_seconds
    with hub.pool.connection() as connection:
        assert presence.connect(connection, first, "a", hub.clock(), window, features=("log.admit",)) is False
        assert features.outdated_devices(connection, [str(first), str(second), str(second)]) == [str(second)]
        assert features.outdated_devices(connection, []) == []
        assert features.outdated_devices(connection, [str(first)], "other") == [str(first)]
        presence.connect(connection, first, "a", hub.clock(), window)
        assert features.outdated_devices(connection, [str(first)]) == [str(first)]
        features.record_features(connection, second, ["log.admit"])
        features.record_features(connection, second, ["log.admit"])  # unchanged: no write
        assert features.outdated_devices(connection, [str(second)]) == []
    # rule E-66: every replaced announcement is kept in row_history, once per change (by the device)
    replaced = [(row[4], row[2]["features"]) for row in history(hub.pool, "device") if "features" in row[2]]
    assert replaced[-1] == (str(second), CURRENT_RUNNER_FEATURES)
    assert (str(first), ["log.admit"]) in replaced
