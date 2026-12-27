"""U-HUB-images (ADR-2020 D-2020-8, package ML-05; `agent_hub.images`, migration `20261223114500_vm_images`): an image
of the VMs is built once by the hub's order and fetched by every device by its address and SHA-256.

- The operator's order: a new build waits, a repeated order of a kind and commit that lives answers that build and
  changes nothing, a newer order supersedes a waiting build of its kind, two orders of a kind at once are serialized
  without a wait, an order whose waiting build a report holds is refused whole without a wait (`503`), and an order
  out of its bounds or for an unknown task is refused.
- The reports: the build's device reports started, built and failed, its serving executor stored and refused; a report
  that does not fit the state, names another attempt or comes from an executor that no longer serves images changes
  nothing; a late report of an ended build answers its state, a report of another device is `404`, a body outside its
  event's closed variant is `400`, and a device's `refused` sends the build back to wait without that device, until its
  fourth placement ends it.
- A stored image is published by its digest and ranked by the order of its build: the newest order's image is current
  whatever finished first, a publication retires all but the two newest of a kind, publications of a kind are
  serialized without a wait (`503` with `Retry-After` while another holds the kind), so are the publications of one
  digest across the kinds (`503` while another kind's publication of it is open), a retirement is never dated
  before its publication, and a device reads the current and previous images and the retired ones it deletes.
- The job sends a build whose device is gone back to wait.
- The operator's commands are parsed, dispatched and print the images and builds.
- An organization's own device is refused, and with the switch off no route exists and the job does nothing.
"""

from __future__ import annotations

import argparse
import io
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import vm_size
from agent_hub.central import buildrule
from agent_hub.centralbuilds.loop import MAX_PLACEMENTS
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.images import jobs, store
from agent_hub.launcher import orders
from agent_hub.platform import cli
from agent_hub.scheduler import occupancy
from tests.platform.contracts.harness import CONTRACTS, load_json
from tests.platform.hub.central.test_central import features
from tests.platform.hub.conftest import HubHarness, switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.support import (
    BUILDS,
    CHANNEL,
    COMMIT,
    IMAGES,
    LISTING,
    OTHER_COMMIT,
    OTHER_SHA,
    SHA,
    SIZE,
    TASK,
    Bench,
    body,
    report_path,
)
from tests.platform.hub.images.support import order as order_build
from tests.platform.hub.orgs.support import World

INVALID = {"contract": False}
INVALID_REPORTS = CONTRACTS / "fixtures" / "api" / "device-image-builds-report.request" / "invalid"
INVALID_ORDERS = CONTRACTS / "fixtures" / "api" / "platform-image-builds.request" / "invalid"


def _job(hub: HubHarness) -> store.Pass | None:
    return jobs.loop(SimpleNamespace(config=hub.config, pool=hub.pool, clock=hub.clock))


def _address(sha256: str = SHA) -> str:
    return f"{CHANNEL}/archive/v1/images/{sha256}"


# --- the order -----------------------------------------------------------------------------------------------------


def test_an_order_waits_once_per_kind_and_commit(bench: Bench) -> None:
    first = bench.order()
    assert first["result"] == "ordered"
    assert first["build"]["state"] == "waiting"
    assert (first["build"]["cpus"], first["build"]["timeout_seconds"], first["build"]["max_bytes"]) == (
        vm_size.DEFAULT_CPUS,
        buildrule.TIMEOUT_DEFAULT,
        store.DEFAULT_MAX_BYTES,
    )
    again = bench.order()
    assert again == {"result": "exists", "build": first["build"]}
    assert bench.rows("SELECT count(*) FROM hub.vm_image_build") == [(1,)]
    assert bench.order("work")["result"] == "ordered"


def test_a_newer_order_supersedes_a_waiting_build_of_its_kind_but_not_a_placed_one(bench: Bench) -> None:
    waiting = bench.order()["build"]["id"]
    placed = bench.order("work")["build"]["id"]
    bench.place(placed)
    bench.order(commit=OTHER_COMMIT)
    bench.order("work", OTHER_COMMIT)
    assert bench.state(waiting)[:2] == ("superseded", store.NEWER_ORDER)
    assert bench.state(placed)[0] == "placed"


def test_an_order_supersedes_every_build_that_can_wait(bench: Bench) -> None:
    """Review 2 of #3098: every build that lived returned to waiting (its executor ended) beside the newest order; one
    order supersedes them all, however many the hub lets live."""
    assert store.SUPERSEDE_LIMIT == store.LISTED_BUILDS + 1
    bench.order()
    bench.rows(
        "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
        " placements, created_at, reason, ordinal) SELECT gen_random_uuid(), b.kind, lpad(to_hex(n), 40, '0'),"
        " b.task_id, b.cpus, b.timeout_seconds, b.max_bytes, 'waiting', 1, b.created_at, 'executor_lost', b.ordinal + n"
        " FROM hub.vm_image_build b, generate_series(1, %s) n RETURNING id",
        store.LISTED_BUILDS,
    )
    newest = bench.order(commit=OTHER_COMMIT)["build"]["id"]
    waiting = bench.rows("SELECT id::text FROM hub.vm_image_build WHERE state = 'waiting'")
    assert waiting == [(newest,)]


def test_an_order_whose_waiting_build_a_report_holds_is_refused_whole_without_a_wait(bench: Bench) -> None:
    """Module docstring of `agent_hub.images.store`, **Order**: a device's late report holds a waiting build of the kind
    (one it refused, which keeps the device in its row) through its claim (`_MINE_LOCKED`); a new order of the kind is
    answered `503 unavailable` with `Retry-After` at once and writes nothing, and ordered again afterwards it
    supersedes the build."""
    waiting = bench.order()["build"]["id"]
    bench.rows(  # as `store._again` writes a refusal: the device, appended with the time of the refusal
        "UPDATE hub.vm_image_build SET reason = 'refused', device_id = r.device, placements = 1,"
        " refused = refused || r.device, refused_at = refused_at || r.at"
        " FROM (SELECT %s::uuid AS device, %s::timestamptz AS at) r WHERE id = %s RETURNING id",
        bench.device.id,
        bench.now,
        waiting,
    )
    with bench.hub.pool.connection() as other, other.transaction():
        held = other.execute(store._MINE_LOCKED, (waiting, bench.device.id, bench.device.id)).fetchone()
        assert held is not None  # the report's claim holds the row
        with pytest.raises(HubError) as raised:
            bench.order(commit=OTHER_COMMIT)
        assert raised.value.code == "unavailable"
        assert raised.value.headers == {"Retry-After": "1"}
        assert bench.rows("SELECT count(*) FROM hub.vm_image_build") == [(1,)]  # nothing written
        newer = {"kind": "golden", "source_commit": OTHER_COMMIT, "task_id": str(bench.task)}
        answer = bench.hub.root.post(BUILDS, json=newer)
        assert answer.status_code == 503, answer.text
        assert answer.headers["Retry-After"] == "1"
    assert bench.state(waiting)[0] == "waiting"
    assert bench.order(commit=OTHER_COMMIT)["result"] == "ordered"
    assert bench.state(waiting)[:2] == ("superseded", store.NEWER_ORDER)


def test_a_failed_build_may_be_ordered_again(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.report(build_id, "failed", reason="exit").json() == {"state": "failed"}
    assert bench.order()["result"] == "ordered"


@pytest.mark.parametrize(
    ("sizes", "code"),
    [
        ({"cpus": 3}, "request_invalid"),
        ({"timeout_seconds": 59}, "request_invalid"),
        ({"max_bytes": 64 * 1024**3 + 1}, "request_invalid"),
    ],
)
def test_an_order_out_of_its_bounds_is_refused(bench: Bench, sizes: dict[str, int], code: str) -> None:
    with pytest.raises(HubError) as raised:
        bench.order("golden", COMMIT, **sizes)
    assert raised.value.code == code
    assert bench.rows("SELECT count(*) FROM hub.vm_image_build") == [(0,)]


def test_the_operator_orders_and_lists_through_the_routes(bench: Bench) -> None:
    order = {"kind": "golden", "source_commit": COMMIT, "task_id": str(bench.task)}
    answer = bench.hub.root.post(BUILDS, json=order)
    assert answer.status_code == 200
    assert answer.json()["result"] == "ordered"
    assert bench.hub.root.post(BUILDS, json=order).json()["result"] == "exists"
    unknown = {**order, "task_id": "01930028-0000-7000-8000-0000000000ff"}
    assert bench.hub.root.post(BUILDS, json=unknown).status_code == 404
    listing = bench.hub.root.get(LISTING).json()
    assert [build["id"] for build in listing["builds"]] == [answer.json()["build"]["id"]]
    assert listing["images"] == []


def test_orders_of_a_kind_are_serialized_without_a_wait(bench: Bench) -> None:
    """Two orders of a kind at once: the second, while the first holds the kind's lock, is refused `conflict` at once
    (the operator orders again), and ordered again afterwards it supersedes the first's waiting build."""
    with bench.hub.pool.connection() as first, first.transaction():
        found = store.order(
            first,
            kind="golden",
            source_commit=COMMIT,
            task_id=bench.task,
            cpus=None,
            timeout_seconds=None,
            max_bytes=None,
            now=bench.now,
        )
        with pytest.raises(HubError) as raised:
            bench.order(commit=OTHER_COMMIT)
        assert raised.value.code == "conflict"
        assert bench.order("work")["result"] == "ordered"  # another kind is not held
    second = bench.order(commit=OTHER_COMMIT)
    assert second["result"] == "ordered"
    assert bench.state(found["build"]["id"])[:2] == ("superseded", store.NEWER_ORDER)


def _order_at(bench: Bench, commit: str, now: Any) -> str:
    """`store.order` of a golden build of `commit` with the clock value `now` (as a request read it before the lock)."""
    with bench.hub.pool.connection() as connection, connection.transaction():
        found = store.order(
            connection,
            kind="golden",
            source_commit=commit,
            task_id=bench.task,
            cpus=None,
            timeout_seconds=None,
            max_bytes=None,
            now=now,
        )
    return str(found["build"]["id"])


def test_the_ranking_follows_the_order_the_kinds_lock_serialized_not_the_clock(bench: Bench) -> None:
    """A delayed order that read the clock first but reached the kind's lock second ranks after the other, and two
    orders of one clock value rank in the order they took the lock: `ordinal`, not `created_at` or the ID."""
    later, earlier = bench.now + timedelta(seconds=10), bench.now
    first = _order_at(bench, "1" * 40, later)
    bench.place(first)
    delayed = _order_at(bench, "2" * 40, earlier)  # its clock value is the older one, its lock came second
    bench.place(delayed)
    third = _order_at(bench, "3" * 40, earlier)  # the same clock value as the delayed one
    bench.place(third)
    ordinals = bench.rows(
        "SELECT id::text, ordinal FROM hub.vm_image_build WHERE id = ANY(%s::uuid[]) ORDER BY ordinal",
        [first, delayed, third],
    )
    assert [row[0] for row in ordinals] == [first, delayed, third]
    for build_id, sha256 in ((third, "c" * 64), (delayed, "b" * 64), (first, "a" * 64)):
        bench.built(build_id, sha256)
        assert bench.stored(build_id, sha256) == {"state": "published"}
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["sha256"], image["state"]) for image in images] == [
        ("c" * 64, "current"),
        ("b" * 64, "previous"),
        ("a" * 64, "retired"),
    ]


def test_an_order_with_an_explicit_null_is_refused_by_the_route(bench: Bench) -> None:
    """`cpus`, `timeout_seconds` and `max_bytes` are left out or integers: null is no default (every invalid fixture
    of the order's contract, through the route)."""
    for path in sorted(INVALID_ORDERS.glob("*.json")):
        found = {**load_json(path), "task_id": str(bench.task)}
        answer = bench.hub.root.post(BUILDS, json=found, extensions=INVALID)
        assert answer.status_code == 400, (path.stem, answer.text)
    assert bench.rows("SELECT count(*) FROM hub.vm_image_build") == [(0,)]


# --- the reports ---------------------------------------------------------------------------------------------------


def test_a_build_is_published_by_its_digest_and_becomes_the_current_image(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.report(build_id, "started").json() == {"state": "started"}
    assert bench.report(build_id, "built", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    assert bench.stored(build_id) == {"state": "published"}
    assert bench.rows(
        "SELECT kind, size_bytes, build_id::text, retired_at FROM hub.vm_image WHERE sha256 = %s", SHA
    ) == [("golden", SIZE, build_id, None)]
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["kind"], image["sha256"], image["state"], image["address"]) for image in images] == [
        ("golden", SHA, "current", _address())
    ]


def test_a_report_that_does_not_fit_changes_nothing(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.stored(build_id) == {"state": "placed"}  # the executor's report before the image was built
    assert bench.report(build_id, "refused", reason="oversized").json() == {"state": "placed"}  # not the executor
    assert bench.report(build_id, "built", executor=True, sha256=SHA, size_bytes=SIZE).json() == {"state": "placed"}
    assert bench.built(build_id) == {"state": "built"}
    assert bench.report(build_id, "started").json() == {"state": "built"}
    assert bench.built(build_id, OTHER_SHA) == {"state": "built"}  # a second built changes nothing
    assert bench.rows("SELECT sha256 FROM hub.vm_image_build WHERE id = %s", build_id) == [(SHA,)]


def test_a_report_of_another_attempt_changes_nothing(bench: Bench) -> None:
    """A build that was lost and placed anew keeps its ID: a delayed report of the first attempt is not the second's."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.place(build_id)  # placed again under the same ID: attempt 2
    assert bench.attempt(build_id) == 2
    assert bench.report(build_id, "built", placements=1, sha256=SHA, size_bytes=SIZE).json() == {"state": "placed"}
    assert bench.report(build_id, "failed", placements=1, reason="exit").json() == {"state": "placed"}
    assert bench.built(build_id) == {"state": "built"}
    assert bench.report(build_id, "stored", executor=True, placements=1, sha256=SHA, size_bytes=SIZE).json() == {
        "state": "built"
    }
    assert bench.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]
    assert bench.stored(build_id) == {"state": "published"}


def test_a_report_of_another_device_or_of_no_build_is_not_found(bench: Bench, world: World, fleet: Fleet) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    stranger = fleet.client(world.device("platform"))
    assert stranger.post(report_path(build_id), json=body("started")).status_code == 404
    unknown = report_path("01930028-0000-7000-8000-0000000000ff")
    assert bench.client.post(unknown, json=body("started")).status_code == 404
    assert bench.state(build_id)[0] == "placed"


def test_a_held_build_answers_its_device_busy_and_a_stranger_not_found(
    bench: Bench, world: World, fleet: Fleet
) -> None:
    """The report claims its build's row only for the build's device or executor and never waits: while another
    transaction holds the row, the device is answered `503` with `Retry-After`, and any other device `404` as for a
    build it cannot see - it neither learns of the build nor holds its row."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    stranger = fleet.client(world.device("platform"))
    with bench.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT 1 FROM hub.vm_image_build WHERE id = %s FOR UPDATE", (build_id,))
        answer = bench.report(build_id, "started")
        assert answer.status_code == 503, answer.text
        assert answer.headers["Retry-After"] == "1"
        assert stranger.post(report_path(build_id), json=body("started")).status_code == 404
    assert bench.state(build_id)[0] == "placed"
    assert bench.report(build_id, "started").json() == {"state": "started"}


@pytest.mark.parametrize("path", sorted(INVALID_REPORTS.glob("*.json")), ids=lambda path: path.stem)
def test_a_report_outside_its_events_closed_variant_is_refused_by_the_route(bench: Bench, path: Path) -> None:
    """Every invalid fixture of the report's contract, sent through the route as a deliberately invalid request: a
    field of another event, a missing field, an explicit null, an unknown event or a missing attempt is `400`."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    answer = bench.client.post(report_path(build_id), json=load_json(path), extensions=INVALID)
    assert answer.status_code == 400, answer.text
    assert bench.state(build_id)[0] == "placed"


def test_an_oversized_image_and_an_archive_that_differs_end_the_build(bench: Bench) -> None:
    small = bench.order(max_bytes=1024**2)["build"]["id"]
    bench.place(small)
    assert bench.report(small, "built", sha256=SHA, size_bytes=1024**2 + 1).json() == {"state": "failed"}
    assert bench.state(small)[:2] == ("failed", "oversized")
    other = bench.order("work")["build"]["id"]
    bench.place(other)
    bench.built(other)
    assert bench.stored(other, OTHER_SHA) == {"state": "failed"}
    assert bench.state(other)[:2] == ("failed", "image_mismatch")
    assert bench.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]


def test_the_executor_refuses_a_built_image(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.built(build_id)
    assert bench.report(build_id, "refused", executor=True, reason="image_incomplete").json() == {"state": "failed"}
    assert bench.state(build_id)[:2] == ("failed", "image_incomplete")


def test_an_image_another_build_published_ends_the_build_failed(bench: Bench) -> None:
    first = bench.publish()
    second = bench.order(commit=OTHER_COMMIT)["build"]["id"]
    bench.place(second)
    bench.built(second)
    assert bench.stored(second) == {"state": "failed"}
    assert bench.state(second)[:2] == ("failed", store.DUPLICATE_IMAGE)
    assert bench.rows("SELECT build_id::text FROM hub.vm_image WHERE sha256 = %s", SHA) == [(first,)]


def test_an_executor_that_no_longer_serves_images_publishes_nothing_and_reads_no_assignment(bench: Bench) -> None:
    """Module docstring of `agent_hub.images.store`, **Reports** and **Reads**: the executor withdraws between `built`
    and `stored` (its feature gone); its `stored` changes nothing, its read names none of the builds it was to keep, and
    the build device's read names no channel of it."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.built(build_id)
    assert [item["id"] for item in bench.executor_client.get(IMAGES).json()["stores"]] == [build_id]
    assert [build["channel"] for build in bench.client.get(IMAGES).json()["builds"]] == [CHANNEL]
    features(bench.central, bench.executor)  # it announces no images any more
    bench.verify()  # the job's next pass verifies it no more
    answer = bench.executor_client.post(report_path(build_id), json=body("stored", 1, sha256=SHA, size_bytes=SIZE))
    assert answer.json() == {"state": "built"}
    assert bench.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]
    assert bench.executor_client.get(IMAGES).json()["stores"] == []
    assert [build["channel"] for build in bench.client.get(IMAGES).json()["builds"]] == [None]


def test_publications_of_a_kind_are_serialized_without_a_wait(bench: Bench) -> None:
    """While another transaction holds the kind's publications (`store.PUBLISH_LOCK`), a `stored` report changes
    nothing and is answered `503 unavailable` with `Retry-After`; sent again, it publishes."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.built(build_id)
    with bench.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s::int4, hashtext(%s))", (store.PUBLISH_LOCK, "golden"))
        answer = bench.report(build_id, "stored", executor=True, sha256=SHA, size_bytes=SIZE)
        assert answer.status_code == 503, answer.text
        assert answer.headers["Retry-After"] == "1"
        assert bench.report(build_id, "stored", executor=True, sha256=SHA, size_bytes=SIZE).status_code == 503
    assert bench.state(build_id)[0] == "built"
    assert bench.stored(build_id) == {"state": "published"}


def test_publications_of_one_digest_across_the_kinds_are_serialized_without_a_wait(bench: Bench) -> None:
    """Module docstring of `agent_hub.images.store`, **Duplicate digests**: a golden and a work build stored the same
    bytes. While the golden one's publication is open in one transaction (its insert of the digest not committed), the
    work one's `stored` in a second transaction holds another kind's lock, finds the digest's lock
    (`store.DIGEST_LOCK`) held and is answered `503 unavailable` with `Retry-After` at once, changing nothing; sent
    again after the first committed, it ends `failed` with `duplicate_image`."""
    golden = bench.order()["build"]["id"]
    work = bench.order("work")["build"]["id"]
    for build_id in (golden, work):
        bench.place(build_id)
        bench.built(build_id)
    bench.renew()
    with bench.hub.pool.connection() as first, first.transaction():
        found = store.report(
            first,
            uuid.UUID(str(bench.executor.id)),
            uuid.UUID(golden),
            store.Report("stored", 1, sha256=SHA, size_bytes=SIZE),
            now=bench.now,
            online_seconds=bench.hub.config.device_online_seconds,
            clock=bench.hub.clock,
        )
        assert found == {"state": "published"}
        answer = bench.report(work, "stored", executor=True, sha256=SHA, size_bytes=SIZE)
        assert answer.status_code == 503, answer.text
        assert answer.headers["Retry-After"] == "1"
        assert bench.state(work)[0] == "built"
    assert bench.rows("SELECT build_id::text FROM hub.vm_image WHERE sha256 = %s", SHA) == [(golden,)]
    assert bench.stored(work) == {"state": "failed"}
    assert bench.state(work)[:2] == ("failed", store.DUPLICATE_IMAGE)


def test_a_retirement_is_never_dated_before_the_publication(bench: Bench) -> None:
    shas = ["4" * 64, "5" * 64, "6" * 64]
    for index, sha256 in enumerate(shas):
        bench.hub.clock.advance(60)
        bench.publish(commit=str(index + 7) * 40, sha256=sha256)
    bench.world.rows("UPDATE hub.vm_image SET retired_at = NULL WHERE sha256 = %s RETURNING sha256", shas[0])
    earlier = bench.now - timedelta(hours=1)
    with bench.hub.pool.connection() as connection, connection.transaction():
        assert store._retire(connection, "golden", earlier) == 1
    assert bench.rows("SELECT retired_at = published_at FROM hub.vm_image WHERE sha256 = %s", shas[0]) == [(True,)]


def test_a_start_order_carries_the_address_in_its_signed_parameters() -> None:
    image = {"sha256": SHA, "size_bytes": SIZE, "address": f"https://archive.example/archive/v1/images/{SHA}"}
    params = {
        "vm_id": "vm-0a1b2c3d",
        "image": image,
        "cpus": 1,
        "memory_mib": 2048,
        "disk_gib": 15,
        "network": "platform",
        "boot": "I2Nsb3VkLWNvbmZpZwo",
    }
    assert orders.checked_params("start", params)["image"] == image
    with pytest.raises(ValueError, match="order parameters out of the contract"):
        orders.checked_params("start", {**params, "image": {**image, "address": "http://archive.example/x"}})
    with pytest.raises(ValueError, match="order parameters out of the contract"):  # left out, never null
        orders.checked_params("start", {**params, "image": {**image, "address": None}})
    without = {"sha256": SHA, "size_bytes": SIZE}
    assert orders.checked_params("start", {**params, "image": without})["image"] == without


def test_the_newest_order_is_current_whatever_finished_first(bench: Bench) -> None:
    """Module docstring of `agent_hub.images.store`, **Ranking**: the images rank by the order of their builds."""
    commits = ["1" * 40, "2" * 40, "3" * 40]
    shas = ["a" * 64, "b" * 64, "c" * 64]
    builds = []
    for commit in commits:  # ordered one after the other, each placed before the next order
        builds.append(bench.order(commit=commit)["build"]["id"])
        bench.place(builds[-1])
        bench.hub.clock.advance(1)
    for build_id, sha256 in zip(builds, shas, strict=True):
        assert bench.built(build_id, sha256) == {"state": "built"}
    assert bench.stored(builds[2], shas[2]) == {"state": "published"}  # the newest order finishes first
    assert bench.stored(builds[1], shas[1]) == {"state": "published"}
    assert bench.stored(builds[0], shas[0]) == {"state": "published"}  # the oldest last: straight to retired
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["sha256"], image["state"]) for image in images] == [
        (shas[2], "current"),
        (shas[1], "previous"),
        (shas[0], "retired"),
    ]
    assert bench.rows("SELECT count(*) FROM hub.vm_image WHERE retired_at IS NULL") == [(store.KEPT,)]


def test_a_late_report_of_an_ended_build_answers_its_state(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.report(build_id, "failed", reason="exit").json() == {"state": "failed"}
    assert bench.report(build_id, "started").json() == {"state": "failed"}
    assert bench.stored(build_id) == {"state": "failed"}
    assert bench.state(build_id)[:2] == ("failed", "exit")


def test_a_refused_build_waits_without_the_refusing_device_until_its_fourth_placement(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    for placement in range(1, MAX_PLACEMENTS + 1):
        bench.place(build_id)
        answer = bench.report(build_id, "failed", reason="refused").json()
        if placement < MAX_PLACEMENTS:
            assert answer == {"state": "waiting"}
            assert bench.state(build_id) == ("waiting", "refused", bench.device.id, placement)
    assert bench.state(build_id)[:2] == ("failed", "refused")


def test_a_refusal_after_the_start_ends_the_build(bench: Bench) -> None:
    """Only a build whose VM does not exist yet (`placed`) waits again after `refused`; a started one ends."""
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.report(build_id, "started").json() == {"state": "started"}
    assert bench.report(build_id, "failed", reason="refused").json() == {"state": "failed"}
    assert bench.state(build_id)[:2] == ("failed", "refused")


# --- the registry and the job --------------------------------------------------------------------------------------


def test_a_publication_retires_all_but_the_two_newest_of_a_kind(bench: Bench) -> None:
    shas = ["1" * 64, "2" * 64, "3" * 64]
    commits = [str(index) * 40 for index in (4, 5, 6)]
    for commit, sha256 in zip(commits, shas, strict=True):
        bench.publish(commit=commit, sha256=sha256)
        bench.hub.clock.advance(60)
    assert bench.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(shas[0],)]
    bench.renew()
    assert _job(bench.hub) is not None
    assert bench.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(shas[0],)]
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["sha256"], image["state"], image["address"]) for image in images] == [
        (shas[2], "current", _address(shas[2])),
        (shas[1], "previous", _address(shas[1])),
        (shas[0], "retired", None),
    ]
    listing = bench.hub.root.get(LISTING).json()["images"]
    assert {image["sha256"]: (image["state"], image["address"]) for image in listing} == {
        shas[2]: ("current", _address(shas[2])),
        shas[1]: ("previous", _address(shas[1])),
        shas[0]: ("retired", None),
    }


def test_the_job_sends_a_build_whose_device_is_gone_back_to_wait(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    bench.renew()
    done = _job(bench.hub)
    assert done is not None
    assert done.lost == 1
    assert done.placed == 0  # the bench's task has a workgroup without devices
    assert bench.state(build_id) == ("waiting", store.LOST, None, 1)


def test_a_device_reads_its_builds_and_the_executor_the_builds_it_keeps(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    seen = bench.client.get(IMAGES).json()
    assert [(build["id"], build["state"], build["executor_id"], build["placements"]) for build in seen["builds"]] == [
        (build_id, "placed", bench.executor.id, 1)
    ]
    assert seen["stores"] == []
    bench.built(build_id)
    bench.renew()
    kept = bench.executor_client.get(IMAGES).json()
    assert kept["builds"] == []
    assert [(item["id"], item["device_id"], item["sha256"], item["placements"]) for item in kept["stores"]] == [
        (build_id, bench.device.id, SHA, 1)
    ]


class _Operator:
    """The operator's client of `agent-hub platform`, answering from the running hub's root client."""

    def __init__(self, hub: HubHarness) -> None:
        self.hub = hub

    def request(self, method: str, target: str, request: Any = None) -> Any:
        root = self.hub.root
        answer = root.request(method, target, json=request) if request is not None else root.get(target)
        assert answer.status_code == 200, answer.text
        return answer.json()


def test_the_operator_commands_are_parsed_dispatched_and_print_images_and_builds(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    operator = _Operator(bench.hub)
    monkeypatch.setattr(cli, "open_operator", lambda args, http, clock: operator)  # the operator's signed connection
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers(dest="command"))
    hub = ["--key-file", "k", "--hub", "https://hub.example"]
    out = io.StringIO()

    def run(*argv: str) -> None:
        assert cli.run(parser.parse_args(["platform", *argv, *hub]), out=out) == cli.EXIT_OK

    order = ["image-build", "--kind", "golden", "--commit", COMMIT, "--task", str(bench.task)]
    run("images")
    run(*order)
    run(*order)
    run("images")
    bench.hub.clock.advance(1)
    run("image-build", "--kind", "golden", "--commit", OTHER_COMMIT, "--task", str(bench.task), "--cpus", "8")
    run("images")
    bench.hub.clock.advance(1)
    published = bench.publish("work", "7" * 40, OTHER_SHA)
    run("images")
    lines = out.getvalue().splitlines()
    assert lines[0] == "no image and no build"
    assert lines[1].startswith(f"image-build golden {COMMIT}: ordered ")
    assert lines[2].startswith(f"image-build golden {COMMIT}: exists ")
    assert lines[3].endswith(f"golden {COMMIT} waiting")
    assert lines[4].startswith(f"image-build golden {OTHER_COMMIT}: ordered ")
    assert lines[5].endswith(f"golden {OTHER_COMMIT} waiting")
    assert lines[6].endswith(f"golden {COMMIT} superseded ({store.NEWER_ORDER})")
    assert lines[7] == f"image work current sha256:{OTHER_SHA} commit {'7' * 40}"
    assert lines[8] == f"build {published} work {'7' * 40} published"
    capsys.readouterr()
    task = str(bench.task)  # a valid task: the commit alone is wrong, so its rejection is the one the parser names
    with pytest.raises(SystemExit):
        parser.parse_args(["platform", "image-build", "--kind", "golden", "--commit", "develop", "--task", task, *hub])
    assert "error: argument --commit:" in capsys.readouterr().err.splitlines()[-1]


def test_an_organizations_own_device_is_forbidden(world: World, fleet: Fleet, bench: Bench) -> None:
    client = fleet.client(org_device_scene(world).device)
    build_id = bench.order()["build"]["id"]
    assert client.get(IMAGES).status_code == 403
    assert client.post(report_path(build_id), json=body("started")).status_code == 403


@switched_off
def test_no_route_exists_and_the_job_does_nothing_while_the_switch_is_off(world: World, fleet: Fleet) -> None:
    """Without the switch nothing of the images exists or runs, and the occupancy counts no image build."""
    hub, device = world.hub, world.device("platform")
    client, task, now = fleet.client(device), uuid.UUID(uuid7()), world.hub.clock()
    world.rows(TASK + " RETURNING id", task, task, task, task, now, now, now)
    build_id = order_build(hub, task)["build"]["id"]
    world.rows(
        "UPDATE hub.vm_image_build SET state = 'placed', device_id = %s, executor_id = %s, placements = 1,"
        " placed_at = %s WHERE id = %s RETURNING id",
        device.id,
        device.id,
        now,
        build_id,
    )
    assert client.get(IMAGES).status_code == 404
    assert client.post(report_path(build_id), json=body("started"), extensions=INVALID).status_code == 404
    request = {"kind": "golden", "source_commit": COMMIT, "task_id": str(task)}
    assert hub.root.post(BUILDS, json=request, extensions=INVALID).status_code == 404
    assert hub.root.get(LISTING, extensions=INVALID).status_code == 404
    assert _job(hub) is None
    assert world.rows("SELECT state FROM hub.vm_image_build WHERE id = %s", build_id) == [("placed",)]
    with hub.pool.connection() as connection:
        assert occupancy.counts(connection, [device.id], locked=False) == {device.id: 0}
