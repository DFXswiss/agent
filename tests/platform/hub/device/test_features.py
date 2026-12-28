"""U-HUB-device (ADR-060 decision 6): the `Agent-Features` header of the live channel (agent_hub.device.features):
parsing, recording on connect (replaced, never merged) and the devices that lack a feature."""

from __future__ import annotations

import pytest

from agent_hub.device import features
from agent_hub.stream import presence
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


def test_every_token_of_a_fully_configured_runner_fits() -> None:
    """A runner with every GitHub way, a CI area, the relay, both attested programs and the second program's login
    announces all its tokens; none is cut off by the bound."""
    announced = (
        *runner_ws.FEATURES,
        runner_ws.DEVICE_FLOW,
        runner_ws.OAUTH_APP,
        runner_ws.OPERATOR_GITHUB,
        runner_ws.CI_CHECKS,
        runner_ws.CENTRAL_BUILD,
        runner_ws.PLACED_CHECK,
        runner_ws.MEASURING,
        runner_ws.PROGRAM_LOGIN,
        *runner_ws.RELAY_FEATURES,
        *runner_ws.CENTRAL_FEATURES,
        *runner_ws.RUNTIME_FEATURES.values(),
        "central.builds",
        "central.builds.socket",
    )
    # capacity.move (ADR-1284), review.once (ADR-1145), subagent.retry (the owner's order of 2026-12-15),
    # code.runner_outdated (agent_hub.compat.KNOWS_CODE), central.revocation (ADR-538 P4) and ci.central_build (the
    # device's end of the archive channel, D-538-6); central.builds and central.builds.socket of a central executor
    # (ADR-538 section 4c points 9 and 11); run.placed (ADR-1776); ready.hub (ADR-1939); ci.placed_check, the checks
    # the hub places on the device (ML-20); model.admin_private (ADR-1907);
    # review.ended (the hub's flag of an ended review); wait.self_pull (ADR-1191);
    # github.release_review (ADR-1821 section 7); model.program_records (ADR-1882); mac.refusal (ADR-1106);
    # loki.pending (ADR-1191); ci.measuring (ADR-2852); start.confirmed and subagent.beside (ADR-2928);
    # log.capacity (contracts/changes/VM-SLOTS.md); work.placed (ML-18); model.program_personal (ADR-1882);
    # login.program_options (ADR-1027)
    # they take the whole bound: the next token raises it
    assert len(set(announced)) == len(announced) == 64 <= features.MAX_FEATURES
    assert features.parse_features(",".join(announced)) == tuple(sorted(announced))
    assert features.CI_CHECKS in announced
    assert features.REVIEW_ONCE in runner_ws.FEATURES  # ADR-1145 as amended 2026-12-15
    assert features.PROGRAM_LOGIN == runner_ws.PROGRAM_LOGIN
    assert features.PROGRAM_OPTIONS in runner_ws.FEATURES


FULL = (
    *runner_ws.FEATURES,
    runner_ws.DEVICE_FLOW,
    runner_ws.OAUTH_APP,
    runner_ws.OPERATOR_GITHUB,
    runner_ws.CI_CHECKS,
    runner_ws.CENTRAL_BUILD,
    runner_ws.PLACED_CHECK,
    runner_ws.MEASURING,
    runner_ws.PROGRAM_LOGIN,
    *runner_ws.RELAY_FEATURES,
    *runner_ws.CENTRAL_FEATURES,
    *runner_ws.RUNTIME_FEATURES.values(),
    "central.builds",
    "central.builds.socket",
)
"""The largest valid announcement of a runner of this release, 64 tokens: the same input as
`test_every_token_of_a_fully_configured_runner_fits`, `ci.placed_check` (ML-20), `model.admin_private` (ADR-1907),
`review.ended`, `wait.self_pull` (ADR-1191), `github.release_review` (ADR-1821 section 7), `model.program_records`
and `model.program_personal` (ADR-1882), `mac.refusal` (ADR-1106), `loki.pending` (ADR-1191), `ci.measuring`
(ADR-2852), `start.confirmed`, `subagent.beside` (ADR-2928), `log.capacity` (contracts/changes/VM-SLOTS.md),
`work.placed` (ML-18) and `login.program_options` (ADR-1027) included."""
PREVIOUS_MAX = 48
"""`MAX_FEATURES` of the hub release before `run.placed` (ADR-1776)."""


def test_a_hub_of_the_previous_bound_keeps_the_largest_announcement_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mixed versions: a hub still on the bound of 48 (released after or rolled back behind the runners) keeps the first
    48 of the 64 sorted tokens of the largest announcement of this release - a fully configured central executor's,
    since `run.placed` (ADR-1776), `ready.hub` (ADR-1939), `ci.placed_check` (ML-20), `model.admin_private`
    (ADR-1907), `review.ended`, `wait.self_pull` (ADR-1191), `github.release_review` (ADR-1821 section 7),
    `model.program_records` and `model.program_personal` (ADR-1882), `mac.refusal` (ADR-1106), `loki.pending`
    (ADR-1191), `ci.measuring` (ADR-2852), `start.confirmed` and `subagent.beside` (ADR-2928), `log.capacity`
    (contracts/changes/VM-SLOTS.md), `work.placed` (ML-18) and `login.program_options` (ADR-1027) each added one - and
    cuts exactly the last sixteen, `review.once` to `work.placed`; every announcement of 48 tokens or fewer stays
    whole."""
    assert {features.RUN_PLACED, runner_ws.PLACED_CHECK, features.ADMIN_PRIVATE, features.REVIEW_ENDED} <= set(FULL)
    assert {features.SELF_PULL, features.RELEASE_REVIEW, features.PROGRAM_RECORDS, features.MAC_REFUSAL} <= set(FULL)
    assert {features.PROGRAM_PERSONAL, features.PROGRAM_OPTIONS} <= set(FULL)
    assert len(set(FULL)) == len(FULL) == PREVIOUS_MAX + 16 == 64
    monkeypatch.setattr(features, "MAX_FEATURES", PREVIOUS_MAX)
    kept = features.parse_features(",".join(FULL))
    assert kept == tuple(sorted(FULL))[:PREVIOUS_MAX]
    cut = [
        "review.once",
        "run.placed",
        "start.confirmed",
        "subagent.beside",
        "subagent.retry",
        "subscriptions",
        "subscriptions.parallel",
        "task.model",
        "telegram",
        "terminal",
        "terminal.files",
        "vm.choice",
        "vm.cpus",
        "vnc",
        "wait.self_pull",
        "work.placed",
    ]
    assert sorted(set(FULL) - set(kept)) == cut
    assert features.parse_features(",".join(FULL[:PREVIOUS_MAX])) == tuple(sorted(FULL[:PREVIOUS_MAX]))


BEFORE_PLACED_CHECK_MAX = 52
"""`MAX_FEATURES` of the hub release before `ci.placed_check` (ML-20)."""


def test_a_hub_of_the_bound_before_ml20_cuts_twelve_tokens_of_the_largest_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed versions of ML-20: a hub still on the bound of 52 keeps every token of the same largest announcement
    (`FULL`, with `ci.placed_check`, `model.admin_private` and `review.ended`) but the last twelve sorted ones:
    `work.placed` (ML-18) and `wait.self_pull` (ADR-1191), which such a hub never reads, `vnc` since
    `github.release_review` (ADR-1821 section 7), `vm.cpus` since `model.program_records` (ADR-1882), `vm.choice`
    since `mac.refusal` (ADR-1106), `terminal.files` since `loki.pending` (ADR-1191), `terminal` since `ci.measuring`
    (ADR-2852), `telegram` and `task.model` since `start.confirmed` and `subagent.beside` (ADR-2928),
    `subscriptions.parallel` since `log.capacity` (contracts/changes/VM-SLOTS.md), `subscriptions` since
    `model.program_personal` (ADR-1882) and `subagent.retry` since `login.program_options` (ADR-1027): until it is
    updated it gives no refused child back and offers no screen, no terminal, no Telegram channel, no change of a task's
    model, no choice or size of a VM and no login of a subscription on a fully configured central executor."""
    assert len(set(FULL)) == len(FULL) == 64
    assert sorted(FULL)[-12:] == [
        "subagent.retry",
        "subscriptions",
        "subscriptions.parallel",
        features.TASK_MODEL,
        "telegram",
        "terminal",
        "terminal.files",
        "vm.choice",
        features.VM_CPUS,
        "vnc",
        features.SELF_PULL,
        features.WORK_PLACED,
    ]
    monkeypatch.setattr(features, "MAX_FEATURES", BEFORE_PLACED_CHECK_MAX)
    assert features.parse_features(",".join(FULL)) == tuple(sorted(FULL))[:-12]


BEFORE_MAC_REFUSAL_MAX = 56
"""`MAX_FEATURES` of the hub release before `mac.refusal` (ADR-1106)."""


def test_a_hub_of_the_bound_of_56_cuts_eight_tokens_of_the_largest_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed versions of ADR-2928: a hub still on the bound of 56 (released after or rolled back behind the runners)
    keeps every token of a fully configured central executor but the last eight sorted ones, `telegram`, `terminal`,
    `terminal.files`, `vm.choice`, `vm.cpus`, `vnc`, `wait.self_pull` and `work.placed`, since `loki.pending`,
    `ci.measuring`, `start.confirmed`, `subagent.beside`, `log.capacity`, `work.placed`, `model.program_personal` and
    `login.program_options`; every announcement of 56 tokens or fewer stays whole."""
    assert len(FULL) == BEFORE_MAC_REFUSAL_MAX + 8
    monkeypatch.setattr(features, "MAX_FEATURES", BEFORE_MAC_REFUSAL_MAX)
    assert features.parse_features(",".join(FULL)) == tuple(sorted(FULL))[:-8]
    windows = ["telegram", "terminal", "terminal.files", "vm.choice"]
    last = [*windows, features.VM_CPUS, "vnc", features.SELF_PULL, features.WORK_PLACED]
    assert sorted(FULL)[-8:] == last
    assert features.parse_features(",".join(FULL[:BEFORE_MAC_REFUSAL_MAX])) == tuple(
        sorted(FULL[:BEFORE_MAC_REFUSAL_MAX])
    )


BEFORE_LOG_CAPACITY_MAX = 60
"""`MAX_FEATURES` of the hub release before `log.capacity` (contracts/changes/VM-SLOTS.md)."""


def test_a_hub_of_the_bound_of_60_cuts_four_tokens_of_the_largest_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed versions of VM-SLOTS: a hub still on the bound of 60 keeps every token of a fully configured central
    executor but the last four sorted ones, `wait.self_pull`, `work.placed` (ML-18), `vnc` since
    `model.program_personal` (ADR-1882) and `vm.cpus` since `login.program_options` (ADR-1027): until it is updated it
    sends that device every hint, places no work VM from or to it and offers no screen of a login and no size of a VM
    there. `log.capacity`, `model.program_personal` and `login.program_options` stay. The bound of this hub takes all
    64 and has room for none: the next token raises it."""
    assert len(FULL) == BEFORE_LOG_CAPACITY_MAX + 4 == features.MAX_FEATURES
    monkeypatch.setattr(features, "MAX_FEATURES", BEFORE_LOG_CAPACITY_MAX)
    kept = features.parse_features(",".join(FULL))
    assert set(FULL) - set(kept) == {features.VM_CPUS, "vnc", features.SELF_PULL, features.WORK_PLACED}
    assert {features.LOG_CAPACITY, features.PROGRAM_PERSONAL, features.PROGRAM_OPTIONS} <= set(kept)


def test_malformed_tokens_never_take_the_room_of_valid_ones() -> None:
    """Malformed, oversized, empty and repeated tokens around the largest announcement are dropped before the bound is
    applied, so every valid token stays."""
    junk = ["", " ", "Run.Placed", "-x", ".y", "a b", "é", "x" * 33, "run.placed", "run.placed ", *FULL[:10]]
    assert features.parse_features(",".join([*junk, *FULL, *junk])) == tuple(sorted(FULL))


def test_the_bound_takes_the_longest_valid_header_whole_and_cuts_only_beyond_it() -> None:
    """At the bound: 64 tokens of 32 characters (2,111 bytes of header value) are kept whole; a 65th valid token is cut,
    always the same one (the tokens are sorted first), never a token of a shorter list."""
    longest = [f"{i:02d}" + "x" * 30 for i in range(features.MAX_FEATURES)]
    header = ",".join(longest)
    assert (len(header), features.MAX_FEATURES) == (2111, 64)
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
