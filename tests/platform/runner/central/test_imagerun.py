"""The central executor's pass of the images of the VMs (ADR-2020 D-2020-8, ML-05 part 2 step 2;
`agent_runner.central.imagerun`): nothing without the field `vm_images` or the role, the stores handed to the archive
channel, the reports `stored` and `refused` with their waits, and what the executor keeps."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import archive, buildrun, buildseams, imagerun, reconcile, role
from agent_runner.credentials import cache
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError

from .test_archive import tls_material

BUILD = "01a27e33-0000-7000-8000-0000000000b1"
OTHER_BUILD = "01a27e33-0000-7000-8000-0000000000b2"
DEVICE = "01a27e33-0000-7000-8000-0000000000c1"
DATA = b"the image of the VMs"
SHA = hashlib.sha256(DATA).hexdigest()
CURRENT, PREVIOUS, RETIRED = "c" * 64, "d" * 64, "e" * 64


def store(**over: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": BUILD,
        "kind": "golden",
        "device_id": DEVICE,
        "max_bytes": 1024 * 1024,
        "state": "built",
        "sha256": SHA,
        "size_bytes": len(DATA),
        "placements": 1,
    }
    found.update(over)
    return found


def image(sha256: str, state: str) -> dict[str, Any]:
    return {"kind": "golden", "sha256": sha256, "size_bytes": 1, "state": state, "address": None}


def field(*stores: dict[str, Any], images: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"vm_images": {"images": images or [], "builds": [], "stores": list(stores)}}


class Hub:
    """The hub's report route: each answer in turn (`None` accepts, an exception is raised)."""

    def __init__(self, *answers: Exception | None) -> None:
        self.answers = list(answers)
        self.posted: list[tuple[str, Mapping[str, Any]]] = []

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert method == "POST"
        answer = self.answers.pop(0) if self.answers else None
        if answer is not None:
            raise answer
        self.posted.append((target, body))
        return {"state": "built"}


def _context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub) -> Any:
    tls_material(tmp_path / "tls")
    config = SimpleNamespace(
        home=tmp_path,
        archive_url="https://archive.example",
        archive_listen=("127.0.0.1", 0),
        archive_tls=tmp_path / "tls",
        platform_root_key=None,
    )
    device = SimpleNamespace(device_id="01a27e33-0000-7000-8000-0000000000e1")
    keys = SimpleNamespace(signing_key=Ed25519PrivateKey.generate, kem_key=X25519PrivateKey.generate)
    lines: list[str] = []
    context = SimpleNamespace(
        config=config,
        identity=SimpleNamespace(device=device, keys=keys),
        log=SimpleNamespace(write=lines.append, flush=lambda: None),
    )
    monkeypatch.setattr(buildrun, "_state", {})  # by `id(context)`: no state of an earlier test's context
    monkeypatch.setattr(imagerun, "_reports", {})
    monkeypatch.setattr(role, "acting", lambda found, desired: True)
    monkeypatch.setattr(cache, "_sync", lambda found: SimpleNamespace(client=hub))
    monkeypatch.setattr(buildrun, "device_keys", lambda found: lambda name: None)
    return context


def _step(context: Any, desired: Any) -> None:
    asyncio.run(imagerun.images_step(cast(Run, SimpleNamespace(context=context, desired=desired))))


def _stop(context: Any) -> None:
    kept = buildrun.existing(context)
    if kept is not None and kept.server is not None:
        kept.server.stop()


def test_the_pass_is_registered_after_the_builds() -> None:
    names = [step.name for step in reconcile.STEPS]
    assert names.index("central_images") == names.index("central_builds") + 1
    assert {step.order for step in reconcile.STEPS if step.name == "central_images"} == {74}


def test_without_the_field_or_the_role_nothing_happens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    context = _context(tmp_path, monkeypatch, hub)
    _step(context, None)
    _step(context, {"central": {}})  # no field: no channel is started for it
    assert buildrun.existing(context) is None
    monkeypatch.setattr(role, "acting", lambda found, desired: False)
    _step(context, field(store()))
    assert buildrun.existing(context) is None
    monkeypatch.setattr(role, "acting", lambda found, desired: True)
    monkeypatch.setattr(buildseams, "channel_ready", lambda found: False)
    _step(context, field(store()))  # the channel is not provisioned
    assert buildrun.existing(context) is None
    assert hub.posted == []


def test_the_stores_go_to_the_channel_and_a_kept_image_is_reported_stored_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(HubTransportError("down"))
    context = _context(tmp_path, monkeypatch, hub)
    try:
        _step(context, field(store()))
        kept = buildrun.state_of(context)
        assert kept.channel is not None
        assert kept.channel.stores == [store()]
        assert kept.channel.host == "archive.example"
        assert hub.posted == []  # no image yet
        (tmp_path / buildrun.IMAGES / SHA).write_bytes(DATA)
        _step(context, field(store()))  # the transport failed: sent again at the next pass
        _step(context, field(store()))
        _step(context, field(store()))
        body = {"event": "stored", "placements": 1, "sha256": SHA, "size_bytes": len(DATA)}
        assert hub.posted == [(f"/v1/device/image-builds/{BUILD}/report", body)]
        _step(context, {"central": {}})  # the field is gone: the channel takes no upload
        assert kept.channel.stores == []
        assert (tmp_path / buildrun.IMAGES / SHA).exists()  # and nothing is removed
    finally:
        _stop(context)


def test_a_stored_report_waits_as_long_as_the_hub_says(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(HubRefusal(503, "unavailable", retry_after=5), HubRefusal(404, "not_found"))
    context = _context(tmp_path, monkeypatch, hub)
    clock = [100.0]
    monkeypatch.setattr(imagerun, "clock", lambda: clock[0])
    (tmp_path / buildrun.IMAGES).mkdir()
    (tmp_path / buildrun.IMAGES / SHA).write_bytes(DATA)
    try:
        _step(context, field(store()))  # 503: held five seconds
        clock[0] = 104.0
        _step(context, field(store()))
        assert len(hub.answers) == 1  # still waiting: nothing was sent
        clock[0] = 105.0
        _step(context, field(store()))  # 404: the hub answered, not sent again
        _step(context, field(store()))
        assert hub.posted == []
        assert hub.answers == []
        _step(context, field(store(placements=2)))  # a new attempt is reported anew
        assert [body["placements"] for _target, body in hub.posted] == [2]
    finally:
        _stop(context)


def test_an_image_of_another_size_is_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    context = _context(tmp_path, monkeypatch, hub)
    (tmp_path / buildrun.IMAGES).mkdir()
    (tmp_path / buildrun.IMAGES / SHA).write_bytes(DATA + b"x")
    try:
        _step(context, field(store()))
        _step(context, field(store(state="started", sha256=None, size_bytes=None)))
        assert hub.posted == []
    finally:
        _stop(context)


def test_a_noted_refusal_is_reported_refused_unless_the_image_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub()
    context = _context(tmp_path, monkeypatch, hub)
    other = store(id=OTHER_BUILD, sha256="a" * 64)
    try:
        _step(context, field(store(), other))
        channel = buildrun.state_of(context).channel
        assert channel is not None
        channel.refusals.update(
            {
                (BUILD, 1): archive.IMAGE_MISMATCH,
                (OTHER_BUILD, 1): archive.OVERSIZED,
                (OTHER_BUILD, 3): archive.OVERSIZED,
            }
        )
        (tmp_path / buildrun.IMAGES / SHA).write_bytes(DATA)  # the first build's image is complete after all
        _step(context, field(store(), other))
        _step(context, field(store(), other))
        events = [(target.split("/")[4], body["event"], body.get("reason")) for target, body in hub.posted]
        assert events == [(BUILD, "stored", None), (OTHER_BUILD, "refused", archive.OVERSIZED)]
        # the refusals stay until their attempt leaves the field; the one reported is in `sent`, never sent again
        refusals = {(BUILD, 1): archive.IMAGE_MISMATCH, (OTHER_BUILD, 1): archive.OVERSIZED}
        assert imagerun.reports_of(context).refusals == refusals
        assert (OTHER_BUILD, 1, "refused") in imagerun.reports_of(context).sent
        _step(context, field())
        assert imagerun.reports_of(context).refusals == {}
        assert imagerun.reports_of(context).sent == set()
    finally:
        _stop(context)


def test_the_executor_keeps_the_images_the_field_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    context = _context(tmp_path, monkeypatch, hub)
    folder = tmp_path / buildrun.IMAGES
    folder.mkdir()
    for name in (CURRENT, PREVIOUS, RETIRED, "f" * 64, SHA, f"{BUILD}.part", f"{OTHER_BUILD}.part"):
        (folder / name).write_bytes(b"x")
    images = [image(CURRENT, "current"), image(PREVIOUS, "previous"), image(RETIRED, "retired")]
    try:
        _step(context, field(store(state="started", sha256=None, size_bytes=None), images=images))
        assert sorted(path.name for path in folder.iterdir()) == sorted([CURRENT, PREVIOUS, f"{BUILD}.part"])
        (folder / SHA).write_bytes(b"x")
        _step(context, field(store(), images=images))
        assert (folder / SHA).exists()  # the image of a store
    finally:
        _stop(context)
    assert buildrun.images_of(context) == folder
    assert archive.ImageStore(folder).size(CURRENT) == 1


def test_a_dormant_start_of_the_channel_does_no_work_of_the_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The channel started for the image builds alone (`buildrun.serve`, without `vm_images`) makes no directory of the
    images, and the pass probes the channel's provisioning (which loads the TLS material) off the runner's loop
    (Review 2 of #3292)."""
    context = _context(tmp_path, monkeypatch, Hub())
    kept = buildrun.state_of(context)
    try:
        buildrun.serve(context, kept, [])
        assert kept.channel is not None
        assert not (tmp_path / buildrun.IMAGES).exists()
    finally:
        _stop(context)
    loop_thread, probed = threading.current_thread(), []

    def probe(found: Any) -> bool:
        probed.append(threading.current_thread())
        return False

    monkeypatch.setattr(buildseams, "channel_ready", probe)
    _step(context, field(store()))
    assert probed
    assert loop_thread not in probed
    assert not (tmp_path / buildrun.IMAGES).exists()


def test_a_failure_of_the_disk_reports_nothing_this_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """While the lookup of an attempt's image fails, neither `stored` nor a noted refusal goes out for that attempt: a
    refusal could end a build whose image is complete (Review 2 of #3292); another attempt's refusal still goes out."""
    looked: list[str] = []

    def failing(self: archive.ImageStore, sha256: str) -> int | None:
        looked.append(sha256)
        raise PermissionError(13, "denied")

    monkeypatch.setattr(archive.ImageStore, "size", failing)
    kept = imagerun.Reports(refusals={(BUILD, 1): archive.IMAGE_MISMATCH, (OTHER_BUILD, 1): archive.OVERSIZED})
    other = store(id=OTHER_BUILD, state="started", sha256=None, size_bytes=None)
    found = imagerun.due(archive.ImageStore(Path("/nonexistent")), [store(), other], kept)
    assert looked == [SHA]
    assert found == [(OTHER_BUILD, {"event": "refused", "placements": 1, "reason": archive.OVERSIZED})]
    monkeypatch.undo()
    found = imagerun.due(archive.ImageStore(Path("/nonexistent")), [store()], kept)  # the lookup works again
    assert found == [(BUILD, {"event": "refused", "placements": 1, "reason": archive.IMAGE_MISMATCH})]


def test_a_wait_starts_when_the_hubs_answer_arrives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wait of a `503` with `Retry-After` counts from the answer's arrival, not from the request's start: a slow
    answer does not shorten it (Review 2 of #3292)."""
    clock = [100.0]

    class SlowHub(Hub):
        async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            clock[0] += 10.0  # the answer arrives ten seconds after the request left
            return await super().request(method, target, body)

    hub = SlowHub(HubRefusal(503, "unavailable", retry_after=5))
    context = _context(tmp_path, monkeypatch, hub)
    monkeypatch.setattr(imagerun, "clock", lambda: clock[0])
    kept = imagerun.Reports()
    body = {"event": "stored", "placements": 1, "sha256": SHA, "size_bytes": len(DATA)}
    asyncio.run(imagerun.send(context, kept, BUILD, body, imagerun.clock()))
    assert kept.waits == {(BUILD, 1, "stored"): 115.0}
    clock[0] = 114.0
    asyncio.run(imagerun.send(context, kept, BUILD, body, imagerun.clock()))
    assert hub.posted == []  # still waiting, nothing sent
    clock[0] = 115.0
    asyncio.run(imagerun.send(context, kept, BUILD, body, imagerun.clock()))
    assert [target for target, _body in hub.posted] == [f"/v1/device/image-builds/{BUILD}/report"]
    assert kept.waits == {}


def test_a_channel_no_longer_provisioned_takes_no_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A running channel whose TLS material no longer loads drops the uploads it admitted (Review 2 of #3292)."""
    context = _context(tmp_path, monkeypatch, Hub())
    try:
        _step(context, field(store()))
        channel = buildrun.state_of(context).channel
        assert channel is not None
        assert channel.stores == [store()]
        monkeypatch.setattr(buildseams, "channel_ready", lambda found: False)
        _step(context, field(store()))
        assert channel.stores == []
    finally:
        _stop(context)


def test_the_due_reports_skip_what_is_not_built() -> None:
    kept = imagerun.Reports()
    stores = [store(state="started", sha256=None, size_bytes=None), store(id=OTHER_BUILD, sha256=1)]
    assert imagerun.due(archive.ImageStore(Path("/nonexistent")), stores, kept) == []
    assert imagerun.kept_images({"images": [image(CURRENT, "current"), "x"]}, stores) == {CURRENT}
