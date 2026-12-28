"""U-HUB-device-api (pull): `GET /v1/device/pull` - rights per scope, kinds, cursors, pages (03-api.md section 6.1)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from agent_hub.device import pull, routes
from agent_hub.errors import HubError
from agent_hub.events import read
from agent_hub.events import store as event_store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.events.support import Scene
from tests.platform.hub.events.test_page_bytes import sized
from tests.platform.hub.events.test_read_segments import STRETCHES, layout
from tests.platform.hub.feed_reads import feed_reads
from tests.platform.hub.orgs.support import World, new_id

NOT_CONTRACT = {"contract": False}


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def kinds(answer: dict[str, Any]) -> list[tuple[str, int, str]]:
    return [(item["scope_id"], item["scope_seq"], item["event"]["header"]["kind"]) for item in answer["events"]]


def fill(scene: Scene) -> str:
    """Org-scope profiles exist from the creation; add wg events, a browser action (a watched kind) and a foreign
    workgroup's event."""
    task, session = scene.start_session()
    response = scene.post(scene.writer, scene.prompt(scene.writer, task), scene.wg_event(scene.writer))
    assert response.status_code == 200, response.text
    scene.append(scene.device, scene.session_event(scene.device, session, "browser.action"))
    scene.append(scene.device, scene.session_event(scene.device, session, "session.output"))
    default = scene.draft.event(
        scene.writer, "settings.workgroup", scope="wg", scope_id=scene.draft.default_wg, wg=scene.draft.default_wg
    )
    assert scene.post(scene.writer, default).status_code == 200
    return session


@pytest.fixture
def every_kind_after() -> Iterator[None]:
    """The gate of the event kinds is one per process (`agent_hub.events.store.configure`): taken again afterwards."""
    yield
    event_store.configure()


@switched_off
def test_switched_off_a_device_names_a_kind_of_the_feature_like_an_unknown_one(
    world: World, fleet: Fleet, every_kind_after: None
) -> None:
    """Off (ADR-906 section 11): the device pull refuses a kind of a switched-off feature exactly like a name that
    is no kind - the same status and body bytes -, alone and among kinds it serves, through the real route with a
    device's signed request. The kinds a device pulled before are answered as before."""
    scene = org_device_scene(world)
    fill(scene)
    client = fleet.client(scene.device)
    assert "filter.profile" in event_store.switched_off()
    assert "filter.profile" in pull.KNOWN_KINDS
    cursor = [f"{scene.wg}:0", f"{scene.org}:0"]
    for named in ("{}", "prompt,{}", "{},org.profile"):
        off = client.get(
            "/v1/device/pull",
            params={"cursor": cursor, "kinds": named.format("filter.profile")},
            extensions=NOT_CONTRACT,
        )
        unknown = client.get(
            "/v1/device/pull", params={"cursor": cursor, "kinds": named.format("nope.kind")}, extensions=NOT_CONTRACT
        )
        assert (off.status_code, off.content) == (unknown.status_code, unknown.content), named
        assert (off.status_code, off.json()) == (400, {"error": "request_invalid", "detail": {"pointers": ["/kinds"]}})
    prompts = client.get("/v1/device/pull", params={"cursor": cursor, "kinds": "prompt,org.profile"})
    assert kinds(prompts.json()) == [(scene.wg, 1, "prompt"), (scene.org, 1, "org.profile")]
    assert len(client.get("/v1/device/pull").json()["events"]) == 6
    with pytest.raises(HubError):
        pull.check_kinds(["filter.profile"])
    pull.check_kinds(["prompt"])
    pull.check_kinds(None)


def test_a_device_names_the_kind_of_the_feature_while_it_is_on(world: World, fleet: Fleet) -> None:
    """On: the kind is a kind of the hub, so a pull may name it. No device receives it - it is no kind of the
    organization a device pulls (`ORG_KINDS`) -, so the answer is empty."""
    scene = org_device_scene(world)
    fill(scene)
    assert event_store.switched_off() == frozenset()
    named = fleet.client(scene.device).get(
        "/v1/device/pull", params={"cursor": f"{scene.org}:0", "kinds": "filter.profile"}
    )
    assert (named.status_code, named.json()) == (200, {"events": [], "more": False})
    assert "filter.profile" not in pull.ORG_KINDS | pull.WG_KINDS


def test_a_device_never_pulls_milestone_events() -> None:
    """The web and the hub read `milestone.profile` and `milestone.item`; they are not delivered to devices
    (ADR-1049), although both are kinds of the workgroup scope."""
    milestone_kinds = ["milestone.profile", "milestone.item"]
    assert not set(milestone_kinds) & (pull.ORG_KINDS | pull.WG_KINDS)
    assert pull.allowed_kinds("wg", [*milestone_kinds, "session.output"]) == ["session.output"]


def test_pull_everything_the_device_reads(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    fill(scene)
    answer = fleet.client(scene.device).get("/v1/device/pull").json()
    org_kinds = [(scene.org, 1, "org.profile"), (scene.org, 2, "wg.profile"), (scene.org, 3, "member.profile")]
    wg_kinds = [(scene.wg, 1, "prompt"), (scene.wg, 2, "settings.workgroup"), (scene.wg, 4, "session.output")]
    expected = sorted([*org_kinds, *wg_kinds], key=lambda item: (item[0], item[1]))
    assert kinds(answer) == expected
    assert answer["more"] is False
    assert all("received_at" in item for item in answer["events"])


def test_the_org_scope_brings_the_skill_settings(world: World, fleet: Fleet) -> None:
    """ADR-433 section 1: the runner keeps the organization's `settings.skills` events for every session start."""
    scene = org_device_scene(world)
    skills = scene.draft.event(scene.admin, "settings.skills", ref=scene.org)
    assert scene.post(scene.admin, skills).status_code == 200
    answer = fleet.client(scene.device).get("/v1/device/pull", params={"cursor": f"{scene.org}:0"}).json()
    assert [kind for scope, _seq, kind in kinds(answer) if scope == scene.org][-1] == "settings.skills"
    assert "settings.skills" in pull.ORG_KINDS


def test_cursors_kinds_and_pages(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    fill(scene)
    client = fleet.client(scene.device)
    after = client.get("/v1/device/pull", params={"cursor": f"{scene.wg}:1"}).json()
    assert kinds(after) == [(scene.wg, 2, "settings.workgroup"), (scene.wg, 4, "session.output")]
    prompts = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:0", f"{scene.org}:0"], "kinds": "prompt"})
    assert kinds(prompts.json()) == [(scene.wg, 1, "prompt")]
    watched = client.get("/v1/device/pull", params={"cursor": f"{scene.wg}:0", "kinds": "browser.action"})
    assert watched.json() == {"events": [], "more": False}
    ordered = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:0", f"{scene.org}:0"], "limit": "4"})
    assert kinds(ordered.json()) == [
        (scene.wg, 1, "prompt"),
        (scene.wg, 2, "settings.workgroup"),
        (scene.wg, 4, "session.output"),
        (scene.org, 1, "org.profile"),
    ]
    assert ordered.json()["more"] is True
    exact = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:0", f"{scene.org}:0"], "limit": "3"})
    assert len(exact.json()["events"]) == 3
    assert exact.json()["more"] is True
    done = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:4", f"{scene.org}:3"], "limit": "1"})
    assert done.json() == {"events": [], "more": False}
    one = client.get("/v1/device/pull", params={"cursor": [f"{scene.org}:2", f"{scene.wg}:4"], "limit": "1"})
    assert kinds(one.json()) == [(scene.org, 3, "member.profile")]
    assert one.json()["more"] is False


def test_pulls_with_moving_cursors_are_one_read(world: World, fleet: Fleet) -> None:
    """ADR-063 section 3, addendum of 2026-12-14: the cursors are the device's position in its feed, not a new read -
    two pulls are one row and a counted repeat. Another `kinds` filter is no new read either: the row never named it
    (ADR-3022)."""
    scene = org_device_scene(world)
    fill(scene)
    client = fleet.client(scene.device)
    first = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:0", f"{scene.org}:0"]})
    later = client.get("/v1/device/pull", params={"cursor": [f"{scene.wg}:4", f"{scene.org}:3"]})
    assert (first.status_code, later.json()) == (200, {"events": [], "more": False})
    assert feed_reads(world.hub, scene.device.id, "read.device.pull") == (1, [1])
    prompts = client.get("/v1/device/pull", params={"cursor": f"{scene.wg}:0", "kinds": "prompt"})
    profiles = client.get("/v1/device/pull", params={"cursor": f"{scene.org}:0", "kinds": "org.profile"})
    assert kinds(prompts.json()) == [(scene.wg, 1, "prompt")]
    assert kinds(profiles.json()) == [(scene.org, 1, "org.profile")]
    assert feed_reads(world.hub, scene.device.id, "read.device.pull") == (2, [1, 1])


def test_a_pull_is_bounded_in_bytes_over_its_scopes(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-29: at most `PAGE_BYTES` of stored events over every scope, always at least one event."""
    scene = org_device_scene(world)
    for _ in range(2):
        assert scene.post(scene.writer, sized(scene)).status_code == 200
    client = fleet.client(scene.device)
    cursors = [f"{scene.wg}:0", f"{scene.org}:0"]

    def pulled(params: dict[str, Any]) -> tuple[list[tuple[str, int]], bool]:
        answer = client.get("/v1/device/pull", params=params).json()
        return [(item["scope_id"], item["scope_seq"]) for item in answer["events"]], answer["more"]

    whole, more = pulled({"cursor": cursors})
    assert (whole[:3], more) == ([(scene.wg, 1), (scene.wg, 2), (scene.org, 1)], False)
    monkeypatch.setattr(pull, "PAGE_BYTES", 1)
    # the first scope leaves an event behind: the page ends there, the org scope is only probed
    assert pulled({"cursor": cursors}) == ([(scene.wg, 1)], True)
    # a scope read to its end leaves the rest of the bound to the next one, which serves at least one event
    assert pulled({"cursor": [f"{scene.wg}:1", f"{scene.org}:0"]}) == ([(scene.wg, 2), (scene.org, 1)], True)


def test_a_pull_ends_when_its_time_is_over(world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: one time over the reads of every scope. Once it is over the pull answers what it holds with `more`, a
    pull that holds nothing yet still reads on, and the cursors behind each answer bring every event once."""
    scene = org_device_scene(world)
    fill(scene)
    client = fleet.client(scene.device)
    heads = {scene.wg: 0, scene.org: 0}

    def pulled() -> tuple[list[tuple[str, int]], bool]:
        params = {"cursor": [f"{scope}:{seq}" for scope, seq in heads.items()]}
        answer = client.get("/v1/device/pull", params=params).json()
        return [(item["scope_id"], item["scope_seq"]) for item in answer["events"]], answer["more"]

    whole, more = pulled()
    assert ({scope for scope, _ in whole}, more) == ({scene.wg, scene.org}, False)
    monkeypatch.setattr(pull, "PAGE_SECONDS", -1.0)
    answers: list[list[tuple[str, int]]] = []
    while more or not answers:
        found, more = pulled()
        answers.append(found)
        heads.update(dict(found))
    assert [{scope for scope, _ in found} for found in answers] == [{scene.wg}, {scene.org}]
    assert [item for found in answers for item in found] == whole


@pytest.mark.parametrize("name", STRETCHES)
def test_a_pull_reads_on_behind_a_stretch_of_other_events(
    world: World, fleet: Fleet, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A stretch of the workgroup's scope without an event a device reads (other kinds, removed rows) ends no scope: the
    pull says `more` until the device holds every event behind it, also once its time is over."""
    scene = org_device_scene(world)
    layout(owner, scene.wg, STRETCHES[name])
    client = fleet.client(scene.device)
    expected = [n for n, kind in enumerate(STRETCHES[name], 1) if kind in pull.WG_KINDS]
    for seconds, limit in ((read.PAGE_SECONDS, 200), (-1.0, 200), (-1.0, 50)):
        monkeypatch.setattr(pull, "PAGE_SECONDS", seconds)
        held, more = [0], True
        while more:
            params = {"cursor": f"{scene.wg}:{held[-1]}", "limit": str(limit)}
            answer = client.get("/v1/device/pull", params=params, extensions={"contract": False}).json()
            found, more = [item["scope_seq"] for item in answer["events"]], answer["more"]
            assert found
            held += found
        assert held[1:] == expected


def test_pull_a_kind_with_an_underscore(world: World, fleet: Fleet) -> None:
    """KOR-52: the `kinds` filter takes the kind of a main agent's name (`task.agent_name`)."""
    scene = org_device_scene(world)
    fill(scene)
    task, _session = scene.start_session()
    named = scene.wg_event(scene.writer, "task.agent_name", task=task)
    assert scene.post(scene.writer, named).status_code == 200
    client = fleet.client(scene.device)
    answer = client.get("/v1/device/pull", params={"cursor": f"{scene.wg}:0", "kinds": "task.agent_name"}).json()
    assert kinds(answer) == [(scene.wg, 5, "task.agent_name")]
    assert answer["events"][0]["event"] == named


def test_heads_and_the_task_and_ref_filters(world: World, fleet: Fleet) -> None:
    """ADR-538 section 6a: `heads=true` names the present position of every requested scope with the page; `task` and
    `ref` narrow every scope to one task's events or to the events with one `ref`, so a device that began a scope at
    its present position fetches exactly what it needs. Neither filter records drained scopes."""
    scene = org_device_scene(world)
    fill(scene)
    task, _session = scene.start_session()
    named = scene.wg_event(scene.writer, "task.agent_name", task=task)
    assert scene.post(scene.writer, named).status_code == 200
    client = fleet.client(scene.device)
    cursors = [f"{scene.wg}:0", f"{scene.org}:0"]
    begun = client.get("/v1/device/pull", params={"cursor": cursors, "kinds": "settings.workgroup", "heads": "true"})
    assert kinds(begun.json()) == [(scene.wg, 2, "settings.workgroup")]
    assert begun.json()["heads"] == {scene.wg: 5, scene.org: 3}
    assert "heads" not in client.get("/v1/device/pull", params={"cursor": cursors}).json()
    one_task = client.get("/v1/device/pull", params={"cursor": f"{scene.wg}:0", "task": task}).json()
    assert kinds(one_task) == [(scene.wg, 5, "task.agent_name")]
    profiles = client.get("/v1/device/pull", params={"cursor": f"{scene.org}:0"}).json()["events"]
    member = profiles[2]["event"]["header"]
    assert member["kind"] == "member.profile"
    by_ref = client.get("/v1/device/pull", params={"cursor": cursors, "ref": member["ref"]}).json()
    assert kinds(by_ref) == [(scene.org, 3, "member.profile")]
    nothing = client.get("/v1/device/pull", params={"cursor": cursors, "ref": new_id()}).json()
    assert nothing == {"events": [], "more": False}
    for params, pointer in (({"task": "nope"}, "/task"), ({"ref": "nope"}, "/ref"), ({"heads": "1"}, "/heads")):
        response = client.get("/v1/device/pull", params={"cursor": cursors, **params}, extensions=NOT_CONTRACT)
        assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}, params


def test_pull_rights(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    fill(scene)
    client = fleet.client(scene.device)
    other = world.public_org()
    for scope in (scene.draft.default_wg, other.id, other.default_wg, new_id()):
        assert error(client.get("/v1/device/pull", params={"cursor": f"{scope}:0"})) == (404, "not_found"), scope
    lonely = fleet.org_device(world.public_org(), {})
    assert fleet.client(lonely).get("/v1/device/pull").json() == {"events": [], "more": False}


def test_pull_query_values(world: World, fleet: Fleet) -> None:
    scene = org_device_scene(world)
    client = fleet.client(scene.device)
    for params, pointer in (
        ({"cursor": scene.wg}, "/cursor"),
        ({"cursor": f"{scene.wg}:-1"}, "/cursor"),
        ({"cursor": [f"{scene.wg}:0", f"{scene.wg}:1"]}, "/cursor"),
        ({"kinds": "Prompt"}, "/kinds"),
        ({"kinds": "no.such"}, "/kinds"),
        ({"limit": "1001"}, "/limit"),
    ):
        response = client.get("/v1/device/pull", params=params, extensions=NOT_CONTRACT)
        assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}, params
    many = [f"{new_id()}:0" for _ in range(10001)]
    response = client.get("/v1/device/pull", params={"cursor": many[:2]}, extensions=NOT_CONTRACT)
    assert error(response) == (404, "not_found")
    with pytest.raises(HubError, match="request_invalid"):
        routes._cursors(many)  # the contract's limit of 10000 cursors (a URL that long exceeds the test client)


@pytest.mark.parametrize("fails", [False, True])
def test_a_pull_reads_one_snapshot_and_hands_its_connection_back_as_it_was(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The `BEGIN` of a pull names the isolation level (ADR-1191): the whole pull reads one snapshot, and whether it
    answers or is refused, the next borrower of its connection gets the level of the database again."""
    scene = org_device_scene(world)
    fill(scene)
    level = "SELECT current_setting('transaction_isolation'), current_setting('default_transaction_isolation')"
    lent: list[Any] = []
    levels: list[tuple[str, str]] = []
    page = pull.pull_page

    def observed(connection: Any, *args: Any, **kwargs: Any) -> pull.PullPage:
        lent.append(connection)
        levels.append(connection.execute(level).fetchone())
        if fails:
            raise HubError("forbidden")
        return page(connection, *args, **kwargs)

    monkeypatch.setattr(pull, "pull_page", observed)
    answer = fleet.client(scene.device).get("/v1/device/pull", params={"cursor": [f"{scene.wg}:0"]})
    assert answer.status_code == (403 if fails else 200), answer.text
    assert levels == [("repeatable read", "read committed")]
    (connection,) = lent
    assert connection.isolation_level is None
    assert connection.autocommit is False
    assert connection.info.transaction_status is psycopg.pq.TransactionStatus.IDLE
    with connection.transaction():
        assert connection.execute(level).fetchone() == ("read committed", "read committed")
