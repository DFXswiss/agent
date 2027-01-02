"""U-HUB-requests (03-api.md section 4.1, E-58): which device serves which purpose. Every row of `GET /v1/me/devices`
names what its device `can`; with `purpose` the hub orders the rows for it and names the `preferred` device, one rule
for the web client and the agent tool (`agent_hub.requests.purposes`). The answer of the scene of
`test_the_hub_prefers_a_device_for_a_login` is the committed fixture
`contracts/fixtures/api/me-devices.response/valid/purpose.json`, which the web client's and the agent tool's tests
read."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.events import ahead, ordered
from agent_hub.requests import device_list, purposes
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.test_choices import named, produce
from tests.platform.hub.walking import refused, walk

FIXTURE = Path(__file__).resolve().parents[4] / "contracts/fixtures/api/me-devices.response/valid/purpose.json"
NO_CONTRACT = {"contract": False}
ADDRESSES = "subscriptions.addresses"
EVERY_LOGIN = ["github.ways", "subscriptions", "subscriptions.parallel", "login.program", "login.program_options"]
EVERY_LOGIN += ["vnc", ADDRESSES]
"""What every runner announces, one without work VMs as well."""
WORK_VMS = {"workvm_disk_base_mib": 0}
"""What the heartbeat of a device with work VMs names, also before the disk of their image was read."""


def _can(features: list[str], *, hosts_logins: bool = True) -> list[str]:
    """`purposes.can` of a device that hosts logins, as an ordinary runner device does."""
    return purposes.can(features, hosts_logins=hosts_logins)


@pytest.mark.parametrize(
    ("features", "expected"),
    [
        ([], ["github_sign_in"]),  # an older runner announces no GitHub ways: it runs the sign-in as before
        (["log.admit"], ["github_sign_in"]),
        (["github.ways"], []),
        (["github.ways", "github.device_flow"], ["github_sign_in"]),
        (["github.ways", "github.operator", "github.oauth_app"], ["github_sign_in", "github_oauth_app"]),
        (["github.ways", "subscriptions", ADDRESSES], ["subscription_login"]),
        # an older runner stores no address with a login (ADR-1892 section 6e): it serves none of either program
        (["github.ways", "subscriptions", "subscriptions.parallel", "vnc", "login.program"], []),
        (["github.ways", "subscriptions.parallel", "vnc", ADDRESSES], []),  # nothing without `subscriptions`
        # a screen only with parallel logins
        (["github.ways", "subscriptions", "vnc", ADDRESSES], ["subscription_login"]),
        (
            ["github.ways", "subscriptions", "subscriptions.parallel", "vnc", ADDRESSES],
            ["subscription_login", "subscription_parallel", "subscription_screen"],
        ),
        # its login program is missing: no subscription purpose, whatever else it announced (2026-12-07)
        (["github.ways", "subscriptions", "subscriptions.parallel", "vnc", "login.cli_missing", ADDRESSES], []),
        (["github.ways", "github.device_flow", "login.cli_missing"], ["github_sign_in"]),
        # the second program's login: only by its own announcement, apart from the first program's login program
        (["github.ways", "login.program", ADDRESSES], ["program_login"]),
        (["github.ways", "subscriptions", "login.cli_missing", "login.program", ADDRESSES], ["program_login"]),
        (["github.ways", "subscriptions", "login.program", ADDRESSES], ["subscription_login", "program_login"]),
        # its options (ADR-1027): a twin of the first program's purposes, never without that login itself
        (["github.ways", "login.program_options", "vnc", ADDRESSES], []),
        (["github.ways", "login.program", "login.program_options", "vnc"], []),
        (["github.ways", "login.program", "vnc", ADDRESSES], ["program_login"]),
        (["github.ways", "login.program", "login.program_options", ADDRESSES], ["program_login", "program_parallel"]),
        (
            ["github.ways", "login.program", "login.program_options", "vnc", ADDRESSES],
            ["program_login", "program_parallel", "program_screen"],
        ),
        # the GitHub approval of a release (ADR-1821 section 7): only by its own announcement
        (["github.ways", "github.release_review"], ["release_review"]),
        (["github.ways", "github.person_act"], ["person_act"]),
    ],
)
def test_what_a_device_can_serve(features: list[str], expected: list[str]) -> None:
    assert _can(features) == expected
    # a device that hosts no logins serves every other purpose alike, and no login of either program
    others = [purpose for purpose in expected if purpose not in purposes.ORG_KEY_PURPOSES]
    assert _can(features, hosts_logins=False) == others


def test_the_second_programs_login_goes_only_to_a_device_that_runs_it() -> None:
    """`program_login`: a device that runs the first program's login but not the second program's (no `login.program`)
    is never preferred, a central executor never takes it in a runner device's place, and with no device that runs it
    the purpose has none."""
    first = ["github.ways", "subscriptions", ADDRESSES]
    both = [*first, "login.program"]
    rows = [
        {**_row("a", online=True, can=_can(first)), "kind": "platform"},
        {**_row("b", online=True, can=_can(both)), "kind": "platform"},
        {**_row("c", online=True, can=_can(first)), "kind": "platform"},
    ]
    assert _order(rows, purposes.PROGRAM_LOGIN) == (["b", "a", "c"], "b")
    assert _order(rows, purposes.SUBSCRIPTION_LOGIN) == (["a", "b", "c"], "a")
    # a central executor takes it in no device's place, also when it announced the login
    assert _order(rows, purposes.PROGRAM_LOGIN, central=frozenset({"c"})) == (["b", "a", "c"], "b")
    rows[2] = {**rows[2], "can": _can(both, hosts_logins=False)}
    assert _order(rows, purposes.PROGRAM_LOGIN, central=frozenset({"c"})) == (["b", "a", "c"], "b")
    assert _order(rows[:1], purposes.PROGRAM_LOGIN) == (["a"], None)
    assert _order(rows[2:], purposes.PROGRAM_LOGIN, central=frozenset({"c"})) == (["c"], None)


def test_a_login_goes_to_a_runner_device_while_devices_of_both_releases_are_connected() -> None:
    """The runners of the release before this one and of this one announce the same: whichever runs on a device, the
    login goes to the runner device and the host of the central executor gets none, for every purpose of a login."""
    rows = [
        {**_row("a", online=True, can=_can(EVERY_LOGIN, hosts_logins=False)), "kind": "platform"},
        {**_row("b", online=True, can=_can(EVERY_LOGIN)), "kind": "platform"},
    ]
    for purpose in sorted(purposes.ORG_KEY_PURPOSES):
        assert _order(rows, purpose, central=frozenset({"a"})) == (["b", "a"], "b"), purpose
        # without a runner device that is online nobody is preferred: the login waits for none on the hub host
        assert _order(rows[:1], purpose, central=frozenset({"a"})) == (["a"], None), purpose
    # what needs no work VM stays with the executor
    assert _order(rows, purposes.CREDENTIAL_CHECK, central=frozenset({"a"}))[1] == "a"


@pytest.mark.parametrize(
    ("plain", "options", "purpose", "screen"),
    [
        (["subscriptions"], ["subscriptions.parallel"], purposes.SUBSCRIPTION_PARALLEL, purposes.SUBSCRIPTION_SCREEN),
        (["login.program"], ["login.program_options"], purposes.PROGRAM_PARALLEL, purposes.PROGRAM_SCREEN),
    ],
    ids=["first-program", "second-program"],
)
def test_a_login_with_options_goes_only_to_a_device_that_takes_them(
    plain: list[str], options: list[str], purpose: str, screen: str
) -> None:
    """Mixed versions, alike for both programs: a device of an older runner takes the plain login only and is never
    preferred for one with options, nor one without a screen for a login that needs it."""
    rows = [
        {**_row("a", online=True, can=_can(["github.ways", ADDRESSES, *plain])), "kind": "platform"},
        {**_row("b", online=True, can=_can(["github.ways", ADDRESSES, *plain, *options])), "kind": "platform"},
        {
            **_row("c", online=True, can=_can(["github.ways", ADDRESSES, *plain, *options, "vnc"])),
            "kind": "platform",
        },
    ]
    assert _order(rows, purpose) == (["b", "c", "a"], "b")
    assert _order(rows, screen) == (["c", "a", "b"], "c")
    assert _order(rows[:1], purpose) == (["a"], None)
    assert _order(rows, purpose, central=frozenset({"c"}))[1] == "b"  # an executor takes no login
    assert {purpose, screen} <= purposes.ORG_KEY_PURPOSES - purposes.CENTRAL_PURPOSES


@pytest.mark.parametrize("review", [purposes.RELEASE_REVIEW, purposes.PERSON_ACT])
def test_a_write_in_a_persons_name_goes_only_to_a_central_executor(review: str) -> None:
    """`release_review` (ADR-1821 section 7) and `person_act` (ADR-3726): no runner device
    is ever chosen, neither one of an organization nor one of the platform; without an online executor that announced it
    nobody is preferred."""
    can = _can(["github.ways", "github.release_review", "github.person_act"])
    rows = [
        {**_row("a", online=True, can=can), "kind": "org"},
        {**_row("b", online=True, can=can), "kind": "platform"},
        {**_row("c", online=True, can=can), "kind": "platform"},
        {**_row("d", online=False, can=can, wgs=("x",)), "kind": "platform"},
        {**_row("e", online=True, can=[]), "kind": "platform"},
    ]
    # the task's device or the workgroup's give a runner device no place either
    assert _order(rows, review, wg="w", first="a", central=frozenset({"c", "d", "e"})) == (["c", "d"], "c")
    ordered, _ = purposes.choose(rows, review, org=None, wg="w", first=None, central=frozenset({"c", "d"}))
    assert [item["in_wg"] for item in ordered] == [True, False]
    assert _order(rows, review, central=frozenset({"d"})) == (["d"], None)
    assert _order(rows, review, central=frozenset({"e"})) == ([], None)
    assert _order(rows, review) == ([], None)


def test_a_device_without_its_login_program_is_never_preferred_for_a_login() -> None:
    """The scene of 2026-12-07: two platform devices online, the one without Claude Code first by ID. The hub prefers
    the other one for every subscription purpose; with only the device without it there is none - also when that
    device still announces the login features beside `login.cli_missing` (the hub's own guard)."""
    full = ["github.ways", "subscriptions", "subscriptions.parallel", "vnc", ADDRESSES]
    missing = [*full, "login.cli_missing"]
    rows = [
        _row("a", online=True, can=_can(missing)),
        _row("b", online=True, can=_can(full)),
    ]
    for purpose in (purposes.SUBSCRIPTION_LOGIN, purposes.SUBSCRIPTION_PARALLEL, purposes.SUBSCRIPTION_SCREEN):
        assert _order(rows, purpose) == (["b", "a"], "b")
    assert _order(rows[:1], purposes.SUBSCRIPTION_LOGIN) == (["a"], None)


def _row(device: str, *, online: bool, can: list[str], org: str = "o", wgs: tuple[str, ...] = ("w",)) -> dict[str, Any]:
    return {"device_id": device, "org_id": org, "wg_ids": list(wgs), "online": online, "can": can}


def _order(rows: list[dict[str, Any]], purpose: str, **scope: Any) -> tuple[list[str], str | None]:
    options = {"org": None, "wg": None, "first": None, **scope}
    ordered, preferred = purposes.choose(rows, purpose, **options)
    return [item["device_id"] for item in ordered], preferred


def test_the_order_and_the_preferred_device() -> None:
    login = ["subscription_login"]
    rows = [
        _row("a", online=True, can=[]),
        _row("b", online=False, can=login),
        _row("c", online=True, can=login, wgs=("x",)),
        _row("d", online=True, can=login),
        _row("e", online=True, can=[], org="p", wgs=("y",)),
    ]
    # the devices that serve the purpose, then online ones, then those of the workgroup, then by ID
    assert _order(rows, "subscription_login", wg="w") == (["d", "c", "b", "a", "e"], "d")
    assert _order(rows, "subscription_login") == (["c", "d", "b", "a", "e"], "c")
    # every device serves a request; only an online one is preferred
    assert _order(rows, "request", wg="w") == (["a", "d", "c", "e", "b"], "a")
    assert _order([_row("b", online=False, can=[])], "request") == (["b"], None)
    assert _order(rows, "github_oauth_app") == (["a", "c", "d", "e", "b"], None)
    # only the rows of an organization
    assert _order(rows, "request", org="p") == (["e"], "e")
    # `in_wg` with a workgroup in the query only
    ordered, _preferred = purposes.choose(rows, "request", org=None, wg="w", first=None)
    assert {item["device_id"]: item["in_wg"] for item in ordered} == {
        "a": True,
        "b": True,
        "c": False,
        "d": True,
        "e": False,
    }
    assert "in_wg" not in purposes.choose(rows, "request", org=None, wg=None, first=None)[0][0]


def test_no_device_serves_the_pull_status() -> None:
    """ADR-1316 work package P2: the hub keeps the state of pull requests (ADR-1137); `pull_status` is no purpose."""
    assert "pull_status" not in purposes.PURPOSES
    assert "pull_status" not in purposes.CENTRAL_PURPOSES


def _presence(desk: Desk) -> None:
    scene, now = desk.scene, desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'test', %s, %s), (%s, 'test', %s, %s)",
            (
                scene.device.id,
                now,
                now - timedelta(seconds=5),
                scene.other_device.id,
                now - timedelta(minutes=5),
                now - timedelta(minutes=2),
            ),
        )
        features = ["github.ways", "github.device_flow", "subscriptions", ADDRESSES, "subscriptions.parallel"]
        connection.execute("UPDATE hub.device SET features = %s WHERE id = %s", (features, scene.device.id))
        connection.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", (scene.other_device.id,))
        connection.execute("UPDATE hub.device SET capacity = capacity || %s", (Jsonb(WORK_VMS),))


@pytest.mark.parametrize("case", ["no-work-vms", "announced-executor", "certified-executor"])
def test_a_login_goes_only_to_a_device_that_reports_work_vms_and_is_no_executor(desk: Desk, case: str) -> None:
    """Every runner announces `vnc` and the logins, also one without work VMs: its login would open no native screen.
    So the work VMs in the heartbeat decide, for a runner of any release, and an executor serves no login whatever its
    host reports. Without another device nobody is preferred; once one that hosts logins is online it is."""
    scene, now = desk.scene, desk.hub.clock()
    _presence(desk)
    first, second = sorted((scene.device.id, scene.other_device.id))  # the order alone would prefer the first
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = %s", (EVERY_LOGIN,))
        connection.execute("UPDATE hub.device_presence SET last_heartbeat_at = %s, disconnected_at = NULL", (now,))
        if case == "no-work-vms":
            gone = "UPDATE hub.device SET capacity = capacity - 'workvm_disk_base_mib' WHERE id = %s"
            connection.execute(gone, (first,))
        elif case == "announced-executor":
            features = [*EVERY_LOGIN, "host.central_executor"]
            connection.execute("UPDATE hub.device SET features = %s WHERE id = %s", (features, first))
        else:
            connection.execute(
                "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
                (first, bytes(64), now),
            )
    for purpose in sorted(purposes.ORG_KEY_PURPOSES):
        query = {"purpose": purpose, "wg": scene.wg}
        answer = scene.writer.browser.get("/v1/me/devices", params=query).json()
        assert answer["preferred"] == second, purpose
        can = {item["device_id"]: purpose in item["can"] for item in answer["devices"]}
        assert can == {first: False, second: True}, purpose
    # every other purpose stays as it was
    assert scene.writer.browser.get("/v1/me/devices", params={"purpose": "request"}).json()["preferred"] == first
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET capacity = capacity - 'workvm_disk_base_mib'")
    for purpose in sorted(purposes.ORG_KEY_PURPOSES):
        assert scene.writer.browser.get("/v1/me/devices", params={"purpose": purpose}).json()["preferred"] is None


def test_the_hub_prefers_a_device_for_a_login(desk: Desk) -> None:
    """The online device that runs logins side by side, before the older runner; the answer is the shared fixture."""
    scene = desk.scene
    _presence(desk)
    query = {"purpose": "subscription_login", "wg": scene.wg}
    answer = scene.writer.browser.get("/v1/me/devices", params=query).json()
    names = {
        scene.device.id: "01930014-0000-7000-8000-000000000014",
        scene.other_device.id: "01930015-0000-7000-8000-000000000015",
        scene.org: "01930001-0000-7000-8000-000000000001",
        scene.wg: "01930002-0000-7000-8000-000000000002",
    }
    produce(FIXTURE, named(answer, names))
    assert named(answer, names) == json.loads(FIXTURE.read_text())
    # without a purpose every row names what it can and nothing is preferred
    plain = scene.writer.browser.get("/v1/me/devices").json()
    assert "preferred" not in plain
    assert {item["device_id"]: item["can"] for item in plain["devices"]} == {
        scene.device.id: ["github_sign_in", "subscription_login", "subscription_parallel"],
        scene.other_device.id: ["github_sign_in"],
    }
    # only the devices of an organization; the stranger's organization lists none of them
    elsewhere = scene.writer.browser.get("/v1/me/devices", params={"purpose": "request", "org": scene.stranger.id})
    assert elsewhere.json() == {"devices": [], "preferred": None}


def test_the_device_of_the_task_comes_first(desk: Desk) -> None:
    """The device of the task's main session comes first; the preferred one is the first that serves and is online."""
    scene = desk.scene
    _presence(desk)
    task, _session = scene.start_session(scene.other_device)
    query = {"purpose": "request", "wg": scene.wg, "task": task}
    answer = scene.writer.browser.get("/v1/me/devices", params=query).json()
    assert ([item["device_id"] for item in answer["devices"]], answer["preferred"]) == (
        [scene.other_device.id, scene.device.id],
        scene.device.id,
    )
    # a task without a placed session names no device: the workgroup's online device first
    unplaced, _session = scene.start_session(placed=False)
    answer = scene.writer.browser.get("/v1/me/devices", params={**query, "task": unplaced}).json()
    assert ([item["device_id"] for item in answer["devices"]], answer["preferred"]) == (
        [scene.device.id, scene.other_device.id],
        scene.device.id,
    )


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({"purpose": "everything"}, (400, "request_invalid", "/purpose")),
        ({"wg": "W"}, (400, "request_invalid", "/purpose")),
        ({"purpose": "pull_status"}, (400, "request_invalid", "/purpose")),  # ADR-1316: no purpose any more
        ({"purpose": "request", "org": "not-a-uuid"}, (400, "request_invalid", "/org")),
        ({"purpose": "request", "task": "TASK"}, (404, "not_found", None)),
        ({"purpose": "request", "task": "STRANGER"}, (404, "not_found", None)),
    ],
)
def test_refused_queries(desk: Desk, query: dict[str, str], expected: tuple[int, str, str | None]) -> None:
    scene = desk.scene
    task, _session = scene.start_session()
    stranger_task = "01930099-0000-7000-8000-000000000099"
    values = {"W": scene.wg, "TASK": stranger_task, "STRANGER": task}
    caller = scene.stranger if query.get("task") == "STRANGER" else scene.writer
    sent = {name: values.get(value, value) for name, value in query.items()}
    response = caller.browser.get("/v1/me/devices", params=sent, extensions=NO_CONTRACT)
    status, code, pointer = expected
    assert (response.status_code, response.json()["error"]) == (status, code)
    if pointer is not None:
        assert response.json()["detail"]["pointers"] == [pointer]


@pytest.mark.parametrize("purpose", purposes.CAPABILITIES)
def test_a_purpose_is_decided_by_the_features_it_reads(purpose: str) -> None:
    """`purposes.READS`: a page orders its devices by these features alone, as by all of a device's (`can`)."""
    every = sorted({feature for asked in purposes.READS.values() for feature in asked})
    for number in range(2 ** len(every)):
        features = [feature for place, feature in enumerate(every) if number >> place & 1]
        asked = [feature for feature in features if feature in purposes.READS[purpose]]
        for hosts in (True, False):
            served = purpose in _can(features, hosts_logins=hosts)
            assert (purpose in _can(asked, hosts_logins=hosts)) == served, (features, hosts)


def test_the_devices_are_read_by_pages(desk: Desk) -> None:
    """Every device once, in the order of the whole list, whose preferred one each page names."""
    scene = desk.scene
    _presence(desk)
    reader = scene.writer.browser
    task, _session = scene.start_session()
    for query in (
        {},
        {"purpose": "subscription_login", "wg": scene.wg},
        {"purpose": "github_sign_in", "org": scene.org},
        {"purpose": "request", "wg": scene.wg, "task": task},
    ):
        whole = reader.get("/v1/me/devices", params=query).json()
        assert (len(whole["devices"]), "total" in whole) == (2, False)
        for limit in (1, 2):
            assert walk(reader, "/v1/me/devices", "devices", limit=limit, **query) == (whole["devices"], {2})
        page = reader.get("/v1/me/devices", params={**query, "limit": "1"}).json()
        assert page.get("preferred") == whole.get("preferred")
    assert walk(scene.stranger.browser, "/v1/me/devices", "devices", limit=1) == ([], {0})
    assert refused(reader, "/v1/me/devices", before="x") == ["/before"]
    for place in ((10**30, -1, -1), (0, 1, -1)):  # no time, no ID
        assert refused(reader, "/v1/me/devices", before=ordered.cursor(place)) == ["/before"]


def test_the_devices_of_a_person_are_read_ahead(desk: Desk) -> None:
    """The scan that names its reads to the system ahead (`agent_hub.events.ahead`), with a plan for the person and with
    one for every person; the list behind it is planned as before."""
    person = desk.uuid(desk.scene.writer)
    for scope in (device_list.Scope(person), device_list.Scope(person, desk.uuid(desk.scene.writer), holders=True)):
        for mode in ("force_custom_plan", "force_generic_plan"):
            with desk.hub.pool.connection() as connection:
                connection.execute(ahead.ON)
                connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Identifier(mode)))
                explained = f"EXPLAIN {scope.workgroups()}{device_list.ASSIGNED_AHEAD}"
                plan = connection.execute(explained, scope.values(), prepare=True).fetchall()
                connection.execute(ahead.OFF)
                for name in ("enable_indexscan", "enable_seqscan"):
                    assert connection.execute(sql.SQL("SHOW {}").format(sql.Identifier(name))).fetchone() == ("on",)
            assert any("Bitmap Heap Scan on device dv" in str(line[0]) for line in plan), (scope, mode, plan)
