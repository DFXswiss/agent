"""U-HUB-capacity (ADR-2970): the model access of a placed test run at the hub - the ask bound to the operation
(`agent_hub.runplace.relay`), the key of the run's VM taken from the attempt's target only, the grant a central executor
stores for it (`agent_hub.central.runs`) and what the run used, booked to its session once.

The scene is the one of `test_run_placement`: the session's device and a second one, both platform devices that take
placed runs, and a central executor that serves the relay beside them.
"""

from __future__ import annotations

import base64
import secrets
from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.central import runs
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import record_features
from agent_hub.runplace import store
from tests.platform.hub.billing.support import price_list
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import CANCEL, REPORT, ROOMY, busy, operation, placed, run
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk

Json = dict[str, Any]
GRANTS = "/v1/device/run-relay-grants"
MODEL = "claude-haiku-4-5"
ASK = {"models": [MODEL], "max_tokens": 1_000_000}


def text(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


KEY, OTHER_KEY = text(bytes(32)), text(bytes([1]) * 32)
UNCHECKED: Json = {"extensions": {"contract": False}}
"""A request the contract refuses is sent all the same: the hub refuses it itself."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


def executor(scene: Moves) -> Actor:
    """A central executor that serves the relay and is online."""
    device, _seq = scene.fleet.platform_device()
    certificate = crypto.make_certificate(
        root_private_key(), device=device.id, seq=len(scene.fleet.platform.entries) - 1
    )
    answer = scene.desk.hub.root.post("/v1/platform/central", json={"certificate": certificate})
    assert answer.json() == {"stored": True}, answer.text
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        record_features(connection, device.id, ["central.relay"])
    scene.desk.online(device, ROOMY)
    return device


def session_with(scene: Moves, kind: str | None = "subscription", *, family: str | None = "claude") -> tuple[str, str]:
    """A working session whose current access is of `kind`, and its `test.run`."""
    _, session = scene.task(state="working")
    scene.desk.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, cause, applied, decided_at)"
        " VALUES (%s, 1, %s, %s, %s, true, %s) ON CONFLICT (session_id) DO UPDATE SET kind = EXCLUDED.kind,"
        " source = EXCLUDED.source, key = NULL, cause = EXCLUDED.cause",
        session,
        kind,
        None if kind is None else "own",
        Jsonb({"trigger": "start", "reason": None if kind is not None else "no_access"}),
        scene.now(),
    )
    scene.desk.execute(
        "UPDATE hub.session SET bound_family = %s, bound_model_id = NULL, model_access = %s WHERE id = %s",
        family,
        kind,
        session,
    )
    return session, operation(scene, session)


def ask(scene: Moves, session: str, op: str, ticket: int = 1, model: Json | None = ASK, **options: Any) -> Any:
    body = run(session, op, ticket)
    body = body if model is None else {**body, "model": model}
    return scene.fleet.client(scene.short).post(PATH, json=body, **options)


def target_of(scene: Moves, answer: Json) -> Actor:
    return scene.short if answer["device_id"] == scene.short.id else scene.room


def report(scene: Moves, answer: Json, event: str, device: Actor | None = None, **extra: Any) -> Any:
    body = {"placement_id": answer["placement_id"], "event": event, **extra}
    return scene.fleet.client(device or target_of(scene, answer)).post(REPORT, json=body)


def accepted(scene: Moves, kind: str = "subscription", *, family: str | None = "claude") -> tuple[str, Json]:
    """A session and the attempt of its run with model access, accepted by its target."""
    session, op = session_with(scene, kind, family=family)
    answer = ask(scene, session, op).json()
    assert answer["state"] == "placed", answer
    assert report(scene, answer, "accepted").json()["state"] == "accepted"
    return session, answer


def grant(answer: Json, key: str = KEY, grant_id: str | None = None) -> Json:
    return {
        "placement_id": answer["placement_id"],
        "grant_id": grant_id or new_id(),
        "run_key": key,
        "sealed": text(secrets.token_bytes(96)),
    }


def post(scene: Moves, device: Actor, *items: Json) -> Json:
    response = scene.fleet.client(device).post(GRANTS, json={"items": list(items)})
    assert response.status_code == 200, response.text
    return dict(response.json())


def listed(scene: Moves, device: Actor) -> list[Json]:
    central = scene.fleet.client(device).get("/v1/device/state").json()["central"]
    return list(central["relay"]["runs"])


def test_the_target_gets_the_grant_an_executor_issued_for_its_key(scene: Moves, published: Any) -> None:
    """The whole way: the ask with the ticket, the key with `alive`, the executor's list, the grant and its end."""
    central = executor(scene)
    session, answer = accepted(scene)
    assert listed(scene, central) == []  # no key yet: nothing to seal to
    published.clear()
    assert report(scene, answer, "alive", run_key=KEY).json()["relay"] == {"state": "waiting"}
    assert central.id in {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}
    [entry] = listed(scene, central)
    assert entry == {
        "placement_id": answer["placement_id"],
        "session_id": session,
        "org_id": scene.desk.org,
        "owner_id": scene.desk.scene.writer.id,
        "run_key": KEY,
        "model": ASK,
        "family": "claude",
        "access": entry["access"],
        "grant_id": None,
    }
    assert entry["access"]["kind"] == "subscription"
    issued = grant(answer)
    assert post(scene, central, issued) == {"stored": [issued["grant_id"]], "refused": []}
    # the same grant again (its answer was lost) counts as stored and writes no second audit row
    assert post(scene, central, issued) == {"stored": [issued["grant_id"]], "refused": []}
    rows = scene.desk.rows("SELECT detail FROM hub.audit WHERE action = 'relay_grant.put'")
    assert rows == [({"stored": 1, "refused": 0},)]
    assert report(scene, answer, "alive", run_key=KEY).json()["relay"] == {
        "state": "granted",
        "grant_id": issued["grant_id"],
        "sealed": issued["sealed"],
    }
    assert listed(scene, central)[0]["grant_id"] == issued["grant_id"]
    # a report without a key never carries the ciphertext, and no device state of the target holds it
    assert "relay" not in report(scene, answer, "alive").json()
    assert issued["sealed"] not in scene.fleet.client(target_of(scene, answer)).get("/v1/device/state").text
    # the run starts and ends: its grant is listed no more, and its executor is told at once
    assert report(scene, answer, "started", token="a" * 32).json()["go"] is True
    assert [run["placement_id"] for run in listed(scene, central)] == [answer["placement_id"]]
    published.clear()
    assert report(scene, answer, "ended", outcome="passed").json()["state"] == "ended"
    assert central.id in {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}
    assert listed(scene, central) == []
    assert "relay" not in report(scene, answer, "alive", run_key=KEY).json()
    assert post(scene, central, grant(answer))["refused"][0]["reason"] == "not_listed"


def test_a_full_list_keeps_the_runs_that_have_a_grant(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The executor ends the grant of a run it finds no longer, so an older run without one never takes its place."""
    central = executor(scene)
    _, older = accepted(scene)
    scene.desk.hub.clock.advance(1)
    _, newer = accepted(scene)
    for answer in (newer, older):
        assert report(scene, answer, "alive", run_key=KEY).status_code == 200
    monkeypatch.setattr(runs, "LIMIT", 1)
    assert [entry["placement_id"] for entry in listed(scene, central)] == [older["placement_id"]]
    issued = grant(newer)
    assert post(scene, central, issued)["stored"] == [issued["grant_id"]]
    assert [entry["placement_id"] for entry in listed(scene, central)] == [newer["placement_id"]]


def test_only_the_target_of_the_attempt_names_the_key_and_reads_the_grant(scene: Moves) -> None:
    central = executor(scene)
    _, answer = accepted(scene)
    foreign = scene.room if target_of(scene, answer) is scene.short else scene.short
    assert report(scene, answer, "alive", foreign, run_key=OTHER_KEY).status_code == 404
    assert listed(scene, central) == []
    assert report(scene, answer, "alive", run_key=KEY).status_code == 200
    post(scene, central, grant(answer))
    refused = report(scene, answer, "alive", foreign, run_key=KEY)
    assert (refused.status_code, "sealed" in refused.text) == (404, False)
    # one key per attempt: another one, also from the target, is refused, and only `alive` carries one
    assert report(scene, answer, "alive", run_key=OTHER_KEY).status_code == 409
    assert report(scene, answer, "accepted", run_key=KEY).status_code == 400
    body = {"placement_id": answer["placement_id"], "event": "alive", "run_key": "A" * 42 + "B"}  # not canonical
    assert scene.fleet.client(target_of(scene, answer)).post(REPORT, json=body, **UNCHECKED).status_code == 400


def test_a_key_of_a_run_that_asked_for_no_model_access_is_refused(scene: Moves) -> None:
    executor(scene)
    session, op = session_with(scene)
    answer = ask(scene, session, op, model=None).json()
    assert report(scene, answer, "accepted").status_code == 200
    assert report(scene, answer, "alive", run_key=KEY).status_code == 400
    assert scene.desk.rows("SELECT 1 FROM hub.run_relay_key") == []


def test_without_an_executor_online_the_target_is_told_that_none_serves(scene: Moves) -> None:
    _, answer = accepted(scene)
    assert report(scene, answer, "alive", run_key=KEY).json()["relay"] == {"state": "unserved"}
    central = executor(scene)  # it comes online while the target still waits: the key is there already
    assert report(scene, answer, "alive", run_key=KEY).json()["relay"] == {"state": "waiting"}
    assert [entry["run_key"] for entry in listed(scene, central)] == [KEY]
    scene.desk.offline(central)
    assert report(scene, answer, "alive", run_key=KEY).json()["relay"] == {"state": "unserved"}


def test_a_grant_is_stored_only_for_a_listed_run_its_key_and_once(scene: Moves) -> None:
    central, second = executor(scene), executor(scene)
    _, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)

    def reasons(device: Actor, *items: Json) -> list[str]:
        return [entry["reason"] for entry in post(scene, device, *items)["refused"]]

    assert reasons(scene.short, grant(answer)) == ["not_central"]
    assert reasons(central, grant({"placement_id": new_id()}), grant(answer, OTHER_KEY)) == ["not_listed", "stale_key"]
    issued = grant(answer)
    # two grants for one run in one push: the first one is the run's
    found = post(scene, central, issued, grant(answer))
    assert (found["stored"], [entry["reason"] for entry in found["refused"]]) == ([issued["grant_id"]], ["granted"])
    # another executor takes no run over, and it is not listed to it
    assert reasons(second, grant(answer)) == ["granted"]
    assert reasons(second, issued) == ["granted"]
    assert (len(listed(scene, central)), listed(scene, second)) == (1, [])
    # a grant ID another run holds already
    scene.desk.hub.clock.advance(1)
    _, other = accepted(scene)
    report(scene, other, "alive", run_key=OTHER_KEY)
    assert reasons(central, grant(other, OTHER_KEY, issued["grant_id"])) == ["granted"]


def test_one_push_stores_the_grants_of_several_runs_each_for_its_own(scene: Moves) -> None:
    """Every grant of a push is stored and read by the target of its own run alone; the push writes one audit row."""
    central = executor(scene)
    _, first = accepted(scene)
    scene.desk.hub.clock.advance(1)
    _, second = accepted(scene)
    issued = [grant(first, KEY), grant(second, OTHER_KEY)]
    for answer, entry in zip((first, second), issued, strict=True):
        found = report(scene, answer, "alive", run_key=entry["run_key"])
        assert found.json()["relay"] == {"state": "waiting"}
    assert post(scene, central, *issued) == {"stored": [entry["grant_id"] for entry in issued], "refused": []}
    for answer, entry in zip((first, second), issued, strict=True):
        assert report(scene, answer, "alive", run_key=entry["run_key"]).json()["relay"] == {
            "state": "granted",
            "grant_id": entry["grant_id"],
            "sealed": entry["sealed"],
        }
    rows = scene.desk.rows("SELECT detail FROM hub.audit WHERE action = 'relay_grant.put'")
    assert rows == [({"stored": 2, "refused": 0},)]


def test_the_grant_of_the_session_is_another_one_and_stays(scene: Moves) -> None:
    """The newest key of a session wins for its own grant: the key and the grant of a run are kept apart from both."""
    central = executor(scene)
    session, answer = accepted(scene)
    own, sealed = new_id(), secrets.token_bytes(80)
    scene.desk.execute(
        "INSERT INTO hub.relay_key (session_id, device_id, boot_key, reported_at) VALUES (%s, %s, %s, %s)",
        session,
        scene.short.id,
        bytes([7]) * 32,
        scene.now(),
    )
    scene.desk.execute(
        "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        own,
        session,
        central.id,
        bytes([7]) * 32,
        sealed,
        scene.now(),
    )
    scene.desk.execute(
        "UPDATE hub.device SET features = array_append(features, 'model.relay') WHERE id = %s", scene.short.id
    )

    def of_session() -> Json:
        state = scene.fleet.client(scene.short).get("/v1/device/state").json()
        [found] = [entry for entry in state["sessions"] if entry["session_id"] == session]
        return dict(found["relay"])

    before = of_session()
    assert (before["grant_id"], before["sealed"]) == (own, text(sealed))
    scene.desk.hub.clock.advance(1)
    scene.desk.online(central, ROOMY)
    report(scene, answer, "alive", run_key=KEY)
    issued = grant(answer)
    post(scene, central, issued)
    assert of_session() == before
    assert scene.desk.rows("SELECT count(*) FROM hub.relay_key") == [(1,)]
    assert scene.desk.rows("SELECT grant_id::text FROM hub.relay_grant") == [(own,)]


def test_the_ask_is_bound_to_the_operation(scene: Moves) -> None:
    session, op = session_with(scene)
    assert ask(scene, session, op).json()["state"] == "placed"
    assert ask(scene, session, op).json()["state"] == "placed"
    for other in (None, {**ASK, "max_tokens": 2}, {**ASK, "models": [MODEL, "claude-opus-5"]}):
        assert ask(scene, session, op, model=other).status_code == 409
        assert ask(scene, session, op, ticket=2, model=other).status_code == 409
    assert scene.desk.rows("SELECT models, max_tokens FROM hub.run_relay_ask") == [([MODEL], 1_000_000)]
    # a ticket whose first poll asked for none never gets one later
    plain = operation(scene, session)
    assert ask(scene, session, plain, ticket=3, model=None).status_code == 200
    assert ask(scene, session, plain, ticket=3).status_code == 409
    # and no second ticket of the same operation brings it either; one that repeats the first ask is a duplicate
    assert ask(scene, session, plain, ticket=4).status_code == 409
    assert ask(scene, session, plain, ticket=4, model=None).json()["duplicate"] is True
    assert ask(scene, session, op, ticket=5).json()["duplicate"] is True
    assert scene.desk.rows("SELECT operation_id::text FROM hub.run_relay_ask") == [(op,)]


@pytest.mark.parametrize(
    ("kind", "family", "model", "words"),
    [
        ("subscription", "claude", "model-unknown", "model-unknown"),
        (None, None, MODEL, "no model access of its own"),
        ("subscription", None, MODEL, "is not one the central model relay serves"),
    ],
    ids=["model", "no-access", "family"],
)
def test_an_access_that_does_not_cover_the_ask_ends_the_ticket(
    scene: Moves, kind: str | None, family: str | None, model: str, words: str
) -> None:
    session, op = session_with(scene, kind, family=family)
    if kind is not None and family is None:  # the session is pinned to a provider with another wire
        scene.desk.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) VALUES (%s, 'codex-app-server', 'openai', 'subscription', 'model-c', %s)",
            session,
            scene.now(),
        )
    answer = ask(scene, session, op, model={"models": [model], "max_tokens": 5}).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "model"), answer
    assert words in answer["message"]
    assert scene.desk.rows("SELECT 1 FROM hub.run_relay_ask") == []


def test_a_session_on_a_device_of_an_organization_gets_none(scene: Moves) -> None:
    session, op = session_with(scene)
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s, vm_class = NULL WHERE id = %s",
        scene.desk.org,
        scene.short.id,
    )
    answer = ask(scene, session, op).json()
    assert (answer["state"], answer["reason"]) == ("impossible", "model"), answer
    assert "platform devices only" in answer["message"]


def test_a_run_with_model_access_goes_to_platform_devices_only(scene: Moves) -> None:
    """The session's device is one; the emptier device of the organization takes the same run without model access."""
    session, op = session_with(scene)
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s",
        scene.desk.org,
        scene.room.id,
    )
    busy(scene, scene.short, 3)
    assert ask(scene, session, op).json()["device_id"] == scene.short.id
    assert ask(scene, session, operation(scene, session), ticket=2, model=None).json()["device_id"] == scene.room.id


@pytest.mark.parametrize("model", [{"models": [], "max_tokens": 5}, {"models": [MODEL]}, {**ASK, "max_tokens": 0}])
def test_an_ask_of_another_form_is_invalid(scene: Moves, model: Json) -> None:
    session, op = session_with(scene)
    assert ask(scene, session, op, model=model, **UNCHECKED).status_code == 400


def test_a_work_start_that_is_no_run_names_no_model(scene: Moves) -> None:
    session, _op = session_with(scene)
    body = {"session_id": session, "ticket": "1" * 16, "cpus": 1, "kind": "work", "action": "poll", "model": ASK}
    assert scene.fleet.client(scene.short).post(PATH, json=body, **UNCHECKED).status_code == 400


def test_a_run_whose_session_lost_its_access_is_listed_to_nobody(scene: Moves) -> None:
    """No family can be told any more: no executor could serve it, so its target waits and the run ends with that."""
    central = executor(scene)
    session, answer = accepted(scene, family=None)
    report(scene, answer, "alive", run_key=KEY)
    assert [entry["family"] for entry in listed(scene, central)] == ["claude"]  # not bound yet: its access tells it
    scene.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    scene.desk.execute(
        "UPDATE hub.session_access SET kind = NULL, source = NULL, key = NULL WHERE session_id = %s", session
    )
    assert listed(scene, central) == []


def used(answer: Json, scene: Moves, **changes: Any) -> Json:
    body = {
        "placement_id": answer["placement_id"],
        "model": MODEL,
        "delta": {
            "requests": 2,
            "input_tokens": 1200,
            "output_tokens": 340,
            "cache_read_tokens": 0,
            "cache_write_tokens": 800,
            "thinking_tokens": 0,
            "cost_micro_usd": 3900,
        },
        "cost_basis": "provider",
        "access_origin": "platform",
        "at": format_time(scene.now()),
    }
    return {**body, **changes}


def push(scene: Moves, device: Actor, seq: int, body: Json, **options: Any) -> tuple[str, str | None]:
    scene.desk.hub.clock.advance(1)
    item = {"origin_seq": seq, "item_kind": "run_usage", "body": body}
    response = scene.fleet.client(device).post("/v1/device/outbox", json={"items": [item]}, **options)
    assert response.status_code == 200, response.text
    [result] = response.json()["results"]
    return result["status"], result.get("error")


def booked(scene: Moves, session: str) -> tuple[Any, ...]:
    """The session's counters, its split by model, its organization's day and its charges."""
    return (
        scene.desk.rows(
            "SELECT requests, input_tokens, output_tokens, cost_micro_usd, context_used_tokens, last_provider"
            " FROM hub.usage_counter WHERE session_id = %s",
            session,
        ),
        scene.desk.rows(
            "SELECT model_id, requests, cost_micro_usd FROM hub.usage_model_counter WHERE session_id = %s"
            " ORDER BY model_id",
            session,
        ),
        scene.desk.rows("SELECT sum(cost_micro_usd)::bigint FROM hub.usage_daily"),
        scene.desk.rows("SELECT kind, session_id::text, quantity ->> 'model' FROM hub.charge"),
    )


def test_what_a_run_used_is_booked_to_its_session_once(scene: Moves) -> None:
    central = executor(scene)
    session, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    # no grant yet: the hub knows no executor that may report
    assert push(scene, central, 1, used(answer, scene)) == ("rejected", "not_found")
    scene.desk.online(central, ROOMY)
    post(scene, central, grant(answer))
    document = price_list()
    scene.desk.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        scene.now() - timedelta(days=1),
        Jsonb(document),
        scene.now(),
    )
    before = scene.desk.rows(
        "SELECT context_used_tokens, last_provider FROM hub.usage_counter WHERE session_id = %s", session
    )
    body = used(answer, scene)
    assert push(scene, central, 2, body) == ("ok", None)
    once = booked(scene, session)
    context = before[0] if before else (0, None)
    assert once == (
        [(2, 1200, 340, 3900, *context)],
        [(MODEL, 2, 3900)],
        [(3900,)],
        [("tokens", session, MODEL)],
    )
    # the same item again (its answer was lost): replayed, nothing counts twice
    assert push(scene, central, 2, body) == ("replayed", None)
    assert booked(scene, session) == once
    # only the grant's executor reports: neither the run's target, its source nor another executor
    for device in (scene.short, scene.room):
        seq = 1 + int(
            scene.desk.rows(
                "SELECT COALESCE(max(last_origin_seq), 0) FROM hub.device_stream WHERE device_id = %s", device.id
            )[0][0]
        )
        assert push(scene, device, seq, body) == ("rejected", "forbidden")
    assert booked(scene, session) == once
    # the last request may end with the run: its usage still counts; an own access spends no budget and no charge
    assert report(scene, answer, "started", token="a" * 32).status_code == 200
    assert report(scene, answer, "ended", outcome="passed").status_code == 200
    own = used(answer, scene, access_origin="own", cost_basis="subscription_equivalent")
    assert push(scene, central, 3, own) == ("ok", None)
    twice = booked(scene, session)
    assert (twice[0][0][:4], twice[1], twice[2:]) == ((4, 2400, 680, 7800), [(MODEL, 4, 7800)], once[2:])


def subscription(scene: Moves, owner: str, kind: str, *, primary: bool = False, orgs: list[str] | None = None) -> str:
    """A subscription record of `owner`, whose use names `orgs`."""
    record = new_id()
    scene.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner,
        kind,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        scene.now(),
        scene.now(),
        primary,
    )
    if orgs is not None:
        scene.desk.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s, %s)",
            record,
            owner,
            Jsonb(orgs),
            scene.now(),
        )
    return record


def test_a_run_usage_item_names_a_record_or_leaves_the_field_out(scene: Moves) -> None:
    """Review 2 of #4450: the contract has no `null` for it."""
    central = executor(scene)
    session, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    scene.desk.online(central, ROOMY)
    post(scene, central, grant(answer))
    before = booked(scene, session)
    empty = used(answer, scene, subscription_id=None)
    assert push(scene, central, 1, empty, **UNCHECKED) == ("rejected", "request_invalid")
    assert booked(scene, session) == before
    assert push(scene, central, 2, used(answer, scene)) == ("ok", None)


@pytest.mark.parametrize("kind", ["claude_subscription", "openai_subscription"])
def test_what_a_run_used_counts_for_the_subscription_that_served_it(scene: Moves, kind: str) -> None:
    """Review 2 of #3329: once per item, under the run's session and its owner, and only for a record that may serve
    that session - the rule of the item `usage`."""
    central = executor(scene)
    session, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    scene.desk.online(central, ROOMY)
    post(scene, central, grant(answer))
    [(owner, org)] = scene.desk.rows("SELECT owner_id::text, org_id::text FROM hub.session WHERE id = %s", session)
    own = subscription(scene, owner, kind, primary=True)
    shared = subscription(scene, owner, kind, orgs=[org])
    elsewhere = subscription(scene, owner, kind, orgs=[new_id()])

    def counted() -> set[tuple[Any, ...]]:
        return set(
            scene.desk.rows(
                "SELECT credential_id::text, user_id::text, requests, input_tokens, output_tokens, cache_write_tokens"
                " FROM hub.subscription_usage WHERE session_id = %s",
                session,
            )
        )

    items = [used(answer, scene, subscription_id=record) for record in (own, shared, elsewhere, new_id())]
    last = used(answer, scene)  # an older executor names none
    for seq, body in enumerate([*items, last], 1):
        assert push(scene, central, seq, body) == ("ok", None)
    once = {(record, owner, 2, 1200, 340, 800) for record in (own, shared)}
    assert counted() == once
    assert push(scene, central, 5, last) == ("replayed", None)
    assert counted() == once
    assert scene.desk.rows("SELECT count(*) FROM hub.token_usage WHERE session_id = %s", session) == [(0,)]


def test_a_cancelled_run_tells_the_executor_of_its_grant(scene: Moves, published: Any) -> None:
    central = executor(scene)
    _, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    post(scene, central, grant(answer))
    published.clear()
    body = {"placement_id": answer["placement_id"], "reason": "operation_ended"}
    assert scene.fleet.client(scene.short).post(CANCEL, json=body).json() == {"state": "cancelled"}
    told = {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}
    assert {central.id, target_of(scene, answer).id} <= told
    assert listed(scene, central) == []


def test_the_list_of_runs_costs_one_statement_while_there_is_none(scene: Moves) -> None:
    class Counting:
        def __init__(self, connection: Any) -> None:
            self.connection, self.count = connection, 0

        def execute(self, *args: Any) -> Any:
            self.count += 1
            return self.connection.execute(*args)

    with scene.desk.hub.pool.connection() as connection:
        counting = Counting(connection)
        assert runs.listed(counting, new_id(), scene.now()) == []  # type: ignore[arg-type]
    assert counting.count == 1


def test_a_run_whose_lease_ran_out_is_listed_no_more_and_gets_no_grant(scene: Moves) -> None:
    """Its target and its source went silent together, so nobody settles the attempt: its grant ends all the same. A
    hub that was away itself judges no lease before it served a whole one."""
    central = executor(scene)
    _, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    assert report(scene, answer, "started", token="a" * 32).json()["go"] is True
    past = int(store.ATTEMPT_LEASE.total_seconds()) + 1
    scene.desk.hub.clock.advance(past)
    scene.desk.online(central, ROOMY)
    store.started()  # the hub comes back: the target had no chance to report yet
    issued = grant(answer)
    assert post(scene, central, issued)["stored"] == [issued["grant_id"]]
    assert [entry["grant_id"] for entry in listed(scene, central)] == [issued["grant_id"]]
    scene.desk.hub.clock.advance(past)
    scene.desk.online(central, ROOMY)
    assert listed(scene, central) == []
    assert post(scene, central, issued)["refused"][0]["reason"] == "not_listed"
    assert scene.desk.rows("SELECT state FROM hub.run_placement") == [("running",)]
    # the target reports again before its source asked: the lease is renewed, and the run is listed with its grant
    assert report(scene, answer, "alive").json()["state"] == "running"
    assert [entry["grant_id"] for entry in listed(scene, central)] == [issued["grant_id"]]


@pytest.mark.parametrize("sealed", ["A" * 97, "A" * 97 + "B"], ids=["length", "trailing-bits"])
def test_a_grant_whose_ciphertext_is_no_canonical_base64url_is_refused(scene: Moves, sealed: str) -> None:
    """The whole push is refused, the good grant before it as well, and nothing is stored."""
    central = executor(scene)
    _, answer = accepted(scene)
    report(scene, answer, "alive", run_key=KEY)
    items = [grant(answer), {**grant(answer), "sealed": sealed}]
    response = scene.fleet.client(central).post(GRANTS, json={"items": items}, **UNCHECKED)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert scene.desk.rows("SELECT 1 FROM hub.run_relay_grant") == []
