"""WM-HUB-switch (ADR-906 section 11, work package WM-01): the forms of the feature file, the switch of every
environment, the environment of a hub by its public URL, the hub configuration that reads the file at its start,
`features` of `GET /v1/config` and the guard that answers a route of a switched-off feature `404 not_found`."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import WebSocket
from psycopg_pool import ConnectionPool
from starlette.websockets import WebSocketDisconnect

from agent_hub import features
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.features import FeaturesInvalid, Switches
from agent_hub.http.pipeline import POLICY_VIOLATION
from agent_hub.http.routing import HubRouter, RouteMatch, make_spec, switched_off
from tests.platform.contracts.harness import CONTRACTS, load_json
from tests.platform.hub.conftest import SWITCHED_OFF, FixedClock, HubHarness, hub_environ, start_hub
from tests.platform.hub.conftest import switched_off as hub_switched_off

HOSTS = load_json(CONTRACTS / "vectors" / "environment" / "hosts.json")["cases"]
FILE: dict[str, Any] = {
    "schema": "features/v1",
    "features": {"work_management": {"environments": {"dev": True, "stg": False, "prd": False, "local": True}}},
}


def changed(path: tuple[str, ...], value: object = None, *, drop: bool = False) -> dict[str, Any]:
    """`FILE` with the value at `path` replaced (or dropped)."""
    data = copy.deepcopy(FILE)
    holder: dict[str, Any] = data
    for key in path[:-1]:
        holder = holder[key]
    if drop:
        del holder[path[-1]]
    else:
        holder[path[-1]] = value
    return data


# ------------------------------------------------------------------------------------------------- the feature file


def test_the_versioned_file_switches_work_management_on_in_dev_and_locally_only() -> None:
    """The decision of ADR-906 section 11: DEV on, STG off, production off; a hub outside the three is on."""
    found = features.load()
    assert json.loads(features.PATH.read_text(encoding="utf-8")) == FILE
    assert found.switches == {"work_management": {"dev": True, "stg": False, "prd": False, "local": True}}
    assert {name: found.of(name).enabled(features.WORK_MANAGEMENT) for name in features.ENVIRONMENTS} == {
        "dev": True,
        "stg": False,
        "prd": False,
        "local": True,
    }


def test_switches_of_an_environment() -> None:
    found = features.parse(FILE)
    on, off = found.of("dev"), found.of("prd")
    assert (on.environment, on.on) == ("dev", frozenset({"work_management"}))
    assert (off.environment, off.on) == ("prd", frozenset())
    assert on.published() == {"work_management": True}
    assert off.published() == {"work_management": False}
    assert not on.enabled("unknown")
    assert features.OFF.published() == {"work_management": False}
    with pytest.raises(FeaturesInvalid, match="'qa' is no environment"):
        found.of("qa")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "features file must be an object"),
        (changed(("more",), 1), "features file has unknown keys: more"),
        (changed(("schema",), drop=True), "features file misses keys: schema"),
        (changed(("schema",), "features/v2"), "schema must be features/v1"),
        (changed(("features",), []), "features must be an object"),
        (changed(("features",), {}), "features misses keys: work_management"),
        (changed(("features", "other"), {}), "features has unknown keys: other"),
        (changed(("features", "work_management"), True), "features.work_management must be an object"),
        (changed(("features", "work_management", "orgs"), []), "features.work_management has unknown keys: orgs"),
        (
            changed(("features", "work_management", "environments"), [True]),
            "features.work_management.environments must be an object",
        ),
        (
            changed(("features", "work_management", "environments", "local"), drop=True),
            "features.work_management.environments misses keys: local",
        ),
        (
            changed(("features", "work_management", "environments", "qa"), True),
            "features.work_management.environments has unknown keys: qa",
        ),
        (
            changed(("features", "work_management", "environments", "stg"), 0),
            "features.work_management.environments.stg must be true or false",
        ),
        (
            changed(("features", "work_management", "environments", "dev"), "true"),
            "features.work_management.environments.dev must be true or false",
        ),
    ],
)
def test_a_file_out_of_form_is_refused(data: object, message: str) -> None:
    with pytest.raises(FeaturesInvalid) as error:
        features.parse(data)
    assert str(error.value) == message


def test_load_reads_the_file_and_refuses_what_it_cannot_read(tmp_path: Path) -> None:
    path = tmp_path / "features.json"
    with pytest.raises(FeaturesInvalid, match="features file unreadable: FileNotFoundError"):
        features.load(path)
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(FeaturesInvalid, match="features file unreadable: UnicodeDecodeError"):
        features.load(path)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(FeaturesInvalid, match="features file is no JSON"):
        features.load(path)
    path.write_text(json.dumps(changed(("features", "work_management", "environments", "prd"), True)), "utf-8")
    assert features.load(path).of("prd").enabled("work_management")
    assert features.switches("https://agent.example.org", path) == Switches("prd", frozenset({"work_management"}))
    assert features.switches("https://stg-agent.example.org", path) == Switches("stg")


# ------------------------------------------------------------------------------------------------- the environment


@pytest.mark.parametrize("case", HOSTS, ids=[case["name"] for case in HOSTS])
def test_the_environment_of_a_hub_comes_from_its_public_host(case: dict[str, Any]) -> None:
    """`contracts/vectors/environment/hosts.json`: outside the three environments (null there) the hub is `local`."""
    assert features.environment_of(case["url"]) == (case["environment"] or "local")


def test_the_vectors_name_every_environment() -> None:
    assert {case["environment"] for case in HOSTS} == {"dev", "stg", "prd", None}
    assert len({case["name"] for case in HOSTS}) == len(HOSTS)


# ------------------------------------------------------------------------------------------------- the configuration


def test_the_configuration_reads_the_switches_of_its_environment(tmp_path: Path) -> None:
    assert load_config(hub_environ()).features == Switches("local", frozenset({"work_management"}))
    for url, expected in (
        ("https://dev-agent.example.org", Switches("dev", frozenset({"work_management"}))),
        ("https://stg-agent.example.org", Switches("stg")),
        ("https://agent.example.org", Switches("prd")),
    ):
        assert load_config(hub_environ(AGENT_HUB_PUBLIC_URL=url)).features == expected
    # the file is the switch: another file, another answer for the same host
    path = tmp_path / "features.json"
    path.write_text(json.dumps(changed(("features", "work_management", "environments", "local"), False)), "utf-8")
    assert load_config(hub_environ(), features_path=path).features == Switches("local")


def test_a_feature_file_out_of_form_stops_the_start(tmp_path: Path) -> None:
    path = tmp_path / "features.json"
    path.write_text(json.dumps(changed(("schema",), "x")), encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_config(hub_environ(), features_path=path)
    assert str(error.value) == "features.json: schema must be features/v1"
    with pytest.raises(ConfigError, match=r"missing\.json: features file unreadable: FileNotFoundError"):
        load_config(hub_environ(), features_path=tmp_path / "missing.json")


def test_a_configuration_built_without_the_file_has_every_feature_off(hub_config: HubConfig) -> None:
    fields = {name: getattr(hub_config, name) for name in ("public", "database", "signing_key", "hub_key_id")}
    built = HubConfig(
        **fields,
        platform_root_key=hub_config.platform_root_key,
        bind_host=hub_config.bind_host,
        bind_port=hub_config.bind_port,
        static_dir=hub_config.static_dir,
        device_online_seconds=hub_config.device_online_seconds,
        platform_budget_usd_per_org_day=None,
        model_catalog=hub_config.model_catalog,
    )
    assert built.features is features.OFF
    assert not built.features.enabled(features.WORK_MANAGEMENT)


# ------------------------------------------------------------------------------------------------- GET /v1/config


def test_config_publishes_the_switches(hub: HubHarness) -> None:
    """A client reads the switch from the hub and holds none of its own (ADR-906 section 11 item 3)."""
    assert hub.anon.get("/v1/config").json()["features"] == {"work_management": True}


@hub_switched_off
def test_config_publishes_a_switched_off_feature(hub: HubHarness) -> None:
    assert hub.config.features is SWITCHED_OFF
    assert hub.anon.get("/v1/config").json()["features"] == {"work_management": False}


# ------------------------------------------------------------------------------------------------- the route guard

router = HubRouter()
CALLS: list[str] = []


@router.get("/v1/test/work", auth="anon", right="anon", feature=features.WORK_MANAGEMENT)
async def work() -> dict[str, Any]:
    CALLS.append("get")
    return {"work": True}


@router.put("/v1/test/work/{item}", auth="browser", right="user", feature=features.WORK_MANAGEMENT)
async def put_work(item: str, body: dict[str, Any]) -> dict[str, Any]:
    CALLS.append("put")
    return {"item": item, **body}


@router.get("/v1/test/plain", auth="anon", right="anon")
async def plain() -> dict[str, Any]:
    return {"plain": True}


@router.hub_websocket("/v1/test/work-ws", auth="anon", right="anon", feature=features.WORK_MANAGEMENT)
async def work_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    await websocket.send_json({"work": True})
    await websocket.close()


@pytest.fixture
def guarded(hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock) -> Iterator[HubHarness]:
    CALLS.clear()
    yield from start_hub(hub_config, hub_pool, clock, routers=[("test", router)])


def test_a_route_of_a_feature_that_is_on_answers(guarded: HubHarness) -> None:
    assert guarded.anon.get("/v1/test/work").json() == {"work": True}
    assert guarded.base.head("/v1/test/work").status_code == 200
    put = guarded.browser().put("/v1/test/work/one", json={"n": 1})
    assert (put.status_code, put.json()) == (200, {"item": "one", "n": 1})
    with guarded.base.websocket_connect("/v1/test/work-ws") as socket:
        assert socket.receive_json() == {"work": True}
    assert CALLS == ["get", "get", "put"]


@hub_switched_off
def test_a_route_of_a_switched_off_feature_is_not_found(guarded: HubHarness) -> None:
    """Off, the hub has no such route for anybody: the answer of an unknown route, also to a signed request (whose
    answer is signed), to a write (nothing ran, no write is recorded) and to a socket; other routes answer."""
    unknown = guarded.anon.get("/v1/test/nothing-here")
    for response in (
        guarded.anon.get("/v1/test/work"),
        guarded.anon.put("/v1/test/work/one", json={"n": 1}),
        guarded.anon.get("/v1/test/work", params={"x": "1"}),
    ):
        assert (response.status_code, response.json()) == (unknown.status_code, unknown.json())
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert guarded.base.head("/v1/test/work").status_code == 404
    browser = guarded.browser()
    signed = browser.put("/v1/test/work/one", json={"n": 1})
    assert (signed.status_code, signed.json(), signed.extensions["hub_signature"]) == (
        404,
        {"error": "not_found"},
        True,
    )
    assert browser.get("/v1/test/work").extensions["hub_signature"] is True
    with pytest.raises(WebSocketDisconnect) as closed, guarded.base.websocket_connect("/v1/test/work-ws"):
        pass
    assert closed.value.code == POLICY_VIOLATION
    assert CALLS == []
    assert guarded.anon.get("/v1/test/plain").json() == {"plain": True}
    with guarded.pool.connection() as connection:
        written = connection.execute("SELECT count(*) FROM hub.audit WHERE action LIKE 'request.%'").fetchone()
    assert written == (0,)


def test_a_declaration_names_a_known_feature() -> None:
    spec = make_spec(
        "GET", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, streaming=False, feature=None
    )
    assert spec.feature is None
    named = make_spec(
        "GET",
        "/v1/x",
        auth="anon",
        right="anon",
        read_resource=None,
        max_body=0,
        streaming=False,
        feature="work_management",
    )
    assert named.feature == "work_management"
    with pytest.raises(ValueError, match=r"GET /v1/x: feature must name a feature of agent_hub\.features"):
        make_spec(
            "GET", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, streaming=False, feature="x"
        )
    with pytest.raises(ValueError, match="feature must name a feature"):
        HubRouter().hub_websocket("/v1/y", auth="anon", right="anon", feature="x")


def test_switched_off_reads_the_feature_of_the_matched_route() -> None:
    on, off = Switches("dev", frozenset({"work_management"})), Switches("prd")
    named = make_spec(
        "GET",
        "/v1/x",
        auth="anon",
        right="anon",
        read_resource=None,
        max_body=0,
        streaming=False,
        feature="work_management",
    )
    plain_spec = make_spec("GET", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, streaming=False)
    assert switched_off(RouteMatch(route=None, spec=named, path_params={}), off)
    assert not switched_off(RouteMatch(route=None, spec=named, path_params={}), on)
    assert not switched_off(RouteMatch(route=None, spec=plain_spec, path_params={}), off)
    assert not switched_off(RouteMatch(route=None, spec=None, path_params={}), off)
