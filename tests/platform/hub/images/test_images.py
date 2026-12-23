"""U-HUB-images (ADR-2020 D-2020-8, package ML-05; `agent_hub.images`, migration `20261223114500_vm_images`): an image
of the VMs is built once by the hub's order and fetched by every device by its address and SHA-256.

- The operator's order: a new build waits, a repeated order of a kind and commit that lives answers that build and
  changes nothing, a newer order supersedes a waiting build of its kind, two orders of a kind at once are serialized
  without a wait, and an order out of its bounds or for an unknown task is refused.
- The reports: the build's device reports started, built and failed, its executor stored and refused; a report that
  does not fit the state changes nothing, a late report of an ended build answers its state, a report of another
  device is `404`, and a device's `refused` sends the build back to wait without that device, until its fourth
  placement ends it.
- A stored image is published by its digest and ranked by the order of its build: the newest order's image is current
  whatever finished first, a publication retires all but the two newest of a kind, and a device reads the current and
  previous images and the retired ones it deletes.
- The job sends a build whose device is gone back to wait, and places nothing without a serving executor.
- An organization's own device is refused, and with the switch off no route exists and the job does nothing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.images import jobs, store
from tests.platform.hub.conftest import HubHarness, switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.support import (
    BUILDS,
    COMMIT,
    IMAGES,
    LISTING,
    OTHER_COMMIT,
    OTHER_SHA,
    SHA,
    SIZE,
    Bench,
    report_path,
)
from tests.platform.hub.orgs.support import World

INVALID = {"contract": False}


def _job(hub: HubHarness) -> store.Pass | None:
    return jobs.loop(SimpleNamespace(config=hub.config, pool=hub.pool, clock=hub.clock))


def _built(sha256: str = SHA, size: int = SIZE) -> dict[str, Any]:
    return {"event": "built", "sha256": sha256, "size_bytes": size}


def _stored(sha256: str = SHA, size: int = SIZE) -> dict[str, Any]:
    return {"event": "stored", "sha256": sha256, "size_bytes": size}


# --- the order -----------------------------------------------------------------------------------------------------


def test_an_order_waits_once_per_kind_and_commit(bench: Bench) -> None:
    first = bench.order()
    assert first["result"] == "ordered"
    assert first["build"]["state"] == "waiting"
    assert (first["build"]["cpus"], first["build"]["timeout_seconds"], first["build"]["max_bytes"]) == (
        store.DEFAULT_CPUS,
        store.DEFAULT_TIMEOUT_S,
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


def test_a_failed_build_may_be_ordered_again(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.client.post(report_path(build_id), json={"event": "failed", "reason": "exit"}).json() == {
        "state": "failed"
    }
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
        bench.order(**sizes)
    assert raised.value.code == code
    assert bench.rows("SELECT count(*) FROM hub.vm_image_build") == [(0,)]


def test_the_operator_orders_and_lists_through_the_routes(bench: Bench) -> None:
    body = {"kind": "golden", "source_commit": COMMIT, "task_id": str(bench.task)}
    answer = bench.hub.root.post(BUILDS, json=body)
    assert answer.status_code == 200
    assert answer.json()["result"] == "ordered"
    assert bench.hub.root.post(BUILDS, json=body).json()["result"] == "exists"
    unknown = {**body, "task_id": "01930028-0000-7000-8000-0000000000ff"}
    assert bench.hub.root.post(BUILDS, json=unknown).status_code == 404
    listing = bench.hub.root.get(LISTING).json()
    assert [build["id"] for build in listing["builds"]] == [answer.json()["build"]["id"]]
    assert listing["images"] == []


# --- the reports ---------------------------------------------------------------------------------------------------


def test_a_build_is_published_by_its_digest_and_becomes_the_current_image(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.client.post(report_path(build_id), json={"event": "started"}).json() == {"state": "started"}
    assert bench.client.post(report_path(build_id), json=_built()).json() == {"state": "built"}
    assert bench.executor_client.post(report_path(build_id), json=_stored()).json() == {"state": "published"}
    assert bench.rows(
        "SELECT kind, size_bytes, build_id::text, retired_at FROM hub.vm_image WHERE sha256 = %s", SHA
    ) == [("golden", SIZE, build_id, None)]
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["kind"], image["sha256"], image["state"]) for image in images] == [("golden", SHA, "current")]
    assert images[0]["address"] is None  # the bench's executor serves no images (`test_images_placement.py`)


def test_a_report_that_does_not_fit_changes_nothing(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.executor_client.post(report_path(build_id), json=_stored()).json() == {"state": "placed"}
    assert bench.client.post(report_path(build_id), json={"event": "refused", "reason": "oversized"}).json() == {
        "state": "placed"
    }
    bench.client.post(report_path(build_id), json=_built())
    assert bench.client.post(report_path(build_id), json={"event": "started"}).json() == {"state": "built"}
    assert bench.state(build_id)[0] == "built"


def test_a_report_of_another_device_or_of_no_build_is_not_found(bench: Bench, world: World, fleet: Fleet) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    stranger = fleet.client(world.device("platform"))
    assert stranger.post(report_path(build_id), json={"event": "started"}).status_code == 404
    assert (
        bench.client.post(report_path("01930028-0000-7000-8000-0000000000ff"), json={"event": "started"}).status_code
        == 404
    )
    assert bench.state(build_id)[0] == "placed"


def test_an_oversized_image_and_an_archive_that_differs_end_the_build(bench: Bench) -> None:
    small = bench.order(max_bytes=1024**2)["build"]["id"]
    bench.place(small)
    assert bench.client.post(report_path(small), json=_built(size=1024**2 + 1)).json() == {"state": "failed"}
    assert bench.state(small)[:2] == ("failed", "oversized")
    other = bench.order("work")["build"]["id"]
    bench.place(other)
    bench.client.post(report_path(other), json=_built())
    assert bench.executor_client.post(report_path(other), json=_stored(OTHER_SHA)).json() == {"state": "failed"}
    assert bench.state(other)[:2] == ("failed", "image_mismatch")
    assert bench.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]


def test_an_image_another_build_published_ends_the_build_failed(bench: Bench) -> None:
    first = bench.publish()
    second = bench.order(commit=OTHER_COMMIT)["build"]["id"]
    bench.place(second)
    bench.client.post(report_path(second), json=_built())
    assert bench.executor_client.post(report_path(second), json=_stored()).json() == {"state": "failed"}
    assert bench.state(second)[:2] == ("failed", store.DUPLICATE_IMAGE)
    assert bench.rows("SELECT build_id::text FROM hub.vm_image WHERE sha256 = %s", SHA) == [(first,)]


def test_a_start_order_carries_the_address_in_its_signed_parameters() -> None:
    from agent_hub.launcher import orders  # noqa: PLC0415 - only this test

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


def test_a_late_report_of_an_ended_build_answers_its_state(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.client.post(report_path(build_id), json={"event": "failed", "reason": "exit"}).json() == {
        "state": "failed"
    }
    assert bench.client.post(report_path(build_id), json={"event": "started"}).json() == {"state": "failed"}
    assert bench.executor_client.post(report_path(build_id), json=_stored()).json() == {"state": "failed"}
    assert bench.state(build_id)[:2] == ("failed", "exit")


def test_a_refused_build_waits_without_the_refusing_device_until_its_fourth_placement(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    for placement in range(1, store.MAX_PLACEMENTS + 1):
        bench.place(build_id)
        answer = bench.client.post(report_path(build_id), json={"event": "failed", "reason": "refused"}).json()
        if placement < store.MAX_PLACEMENTS:
            assert answer == {"state": "waiting"}
            assert bench.state(build_id) == ("waiting", "refused", bench.device.id, placement)
    assert bench.state(build_id)[:2] == ("failed", "refused")


# --- the registry and the job --------------------------------------------------------------------------------------


def test_a_publication_retires_all_but_the_two_newest_of_a_kind(bench: Bench) -> None:
    shas = ["1" * 64, "2" * 64, "3" * 64]
    commits = [str(index) * 40 for index in (4, 5, 6)]
    for commit, sha256 in zip(commits, shas, strict=True):
        bench.publish(commit=commit, sha256=sha256)
        bench.hub.clock.advance(60)
    assert bench.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(shas[0],)]
    assert _job(bench.hub) is not None
    assert bench.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(shas[0],)]
    images = bench.client.get(IMAGES).json()["images"]
    assert [(image["sha256"], image["state"], image["address"]) for image in images] == [
        (shas[2], "current", None),
        (shas[1], "previous", None),
        (shas[0], "retired", None),
    ]
    states = {image["sha256"]: image["state"] for image in bench.hub.root.get(LISTING).json()["images"]}
    assert states == {shas[2]: "current", shas[1]: "previous", shas[0]: "retired"}


def test_the_job_sends_a_build_whose_device_is_gone_back_to_wait(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    done = _job(bench.hub)
    assert done is not None
    assert done.lost == 1
    assert done.placed == 0  # no central executor serves the images in this scene
    assert bench.state(build_id) == ("waiting", store.LOST, None, 1)


def test_a_device_reads_its_builds_and_the_executor_the_builds_it_keeps(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    seen = bench.client.get(IMAGES).json()
    assert [(build["id"], build["state"], build["executor_id"]) for build in seen["builds"]] == [
        (build_id, "placed", bench.executor.id)
    ]
    assert seen["stores"] == []
    bench.client.post(report_path(build_id), json=_built())
    kept = bench.executor_client.get(IMAGES).json()
    assert kept["builds"] == []
    assert [(item["id"], item["device_id"], item["sha256"]) for item in kept["stores"]] == [
        (build_id, bench.device.id, SHA)
    ]


class _Operator:
    """The operator's client of `agent-hub platform`, answering from the running hub's root client."""

    def __init__(self, hub: HubHarness) -> None:
        self.hub = hub

    def request(self, method: str, target: str, body: Any = None) -> Any:
        answer = self.hub.root.request(method, target, json=body) if body is not None else self.hub.root.get(target)
        assert answer.status_code == 200, answer.text
        return answer.json()


def test_the_operator_command_orders_and_lists(bench: Bench) -> None:
    import argparse  # noqa: PLC0415 - only this test
    import io  # noqa: PLC0415 - only this test

    from agent_hub.platform import cli  # noqa: PLC0415 - only this test

    operator: Any = _Operator(bench.hub)
    out = io.StringIO()
    cli.show_images(operator, out)
    args = argparse.Namespace(
        kind="golden", commit=COMMIT, task=str(bench.task), cpus=None, timeout_seconds=None, max_bytes=None
    )
    cli.order_image(operator, args, out)
    cli.order_image(operator, args, out)
    cli.show_images(operator, out)
    bench.hub.clock.advance(1)
    cli.order_image(operator, argparse.Namespace(**{**vars(args), "commit": OTHER_COMMIT, "cpus": 8}), out)
    cli.show_images(operator, out)
    lines = out.getvalue().splitlines()
    assert lines[0] == "no image and no build"
    assert lines[1].startswith(f"image-build golden {COMMIT}: ordered ")
    assert lines[2].startswith(f"image-build golden {COMMIT}: exists ")
    assert lines[3].endswith(f"golden {COMMIT} waiting")
    assert lines[4].startswith(f"image-build golden {OTHER_COMMIT}: ordered ")
    assert lines[5].endswith(f"golden {OTHER_COMMIT} waiting")
    assert lines[6].endswith(f"golden {COMMIT} superseded ({store.NEWER_ORDER})")
    with pytest.raises(argparse.ArgumentTypeError):
        cli.commit_text("develop")


def test_an_organizations_own_device_is_forbidden(world: World, fleet: Fleet, bench: Bench) -> None:
    client = fleet.client(org_device_scene(world).device)
    build_id = bench.order()["build"]["id"]
    assert client.get(IMAGES).status_code == 403
    assert client.post(report_path(build_id), json={"event": "started"}).status_code == 403


@switched_off
def test_no_route_exists_and_the_job_does_nothing_while_the_switch_is_off(bench: Bench) -> None:
    build_id = bench.order()["build"]["id"]
    bench.place(build_id)
    assert bench.client.get(IMAGES).status_code == 404
    assert bench.client.post(report_path(build_id), json={"event": "started"}, extensions=INVALID).status_code == 404
    body = {"kind": "golden", "source_commit": COMMIT, "task_id": str(bench.task)}
    assert bench.hub.root.post(BUILDS, json=body, extensions=INVALID).status_code == 404
    assert bench.hub.root.get(LISTING, extensions=INVALID).status_code == 404
    assert _job(bench.hub) is None
    assert bench.state(build_id)[0] == "placed"
