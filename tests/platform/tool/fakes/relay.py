"""Device requests of the hub fake as the hub runs them (`agent_hub.requests.routes` and `store`, 03-api.md section
4.10) and the device side for the tests:

- `POST /v1/device-requests {envelope}`: the envelope verifies with the caller's identity (crypto codes as the hub
  answers them), `header.user` is the caller (`403 forbidden`), the kind is a known one (`400 header_invalid`), a
  follow-up names an earlier request of the same user, device and kind (`400 params_invalid`), the device may read the
  user's `CK` by the logs (`403 device_not_assigned`); a plaintext `org_id` (a company account, KOR-47) is accepted for
  a `github.connect` of an admin of that org only (`403 forbidden`) and kept with the request; the same ID again is
  `replayed` when identical, else `409 id_conflict`; a new root request ends an active one of the same user, device,
  kind and plaintext `slot` (`failed`; KOR-73: roots of different slots run side by side) - a `telegram.link` ends the
  user's open one on any device, and goes only to the device of the newest main session of the user's hosted
  orchestrator (`403 device_not_assigned` otherwise, `agent_hub.requests.store._telegram_slot`) whose announced
  features (`features`, when set) name `telegram` (`409 peer_outdated` with the device otherwise); a
  `telegram.message` (ADR-5556) goes to that device as well, is `409 conflict` (`no_orchestrator`) while there is
  none, takes no follow-up and never ends another one; a follow-up is
  accepted only while its root is active and is itself no follow-up (`400 params_invalid`,
  `agent_hub.requests.store`); a `telegram.link` of the user's agent is taken as the hub takes it (also of the hosted
  orchestrator's agent, which runs it for its user, ADR-1528);
- `GET /v1/device-requests/{id}` (owner, else `404`): state, expiry, the responses in `seq` order and the relayed
  `picture` of a check for humans (`relay_picture`, `verify`; the hub's rule: only while the request is active and
  until the response after its `verify`, ADR-100 amendment of 2026-12-12);
- `GET /v1/me/devices` without seeded rows lists the devices the logs make eligible (assigned to a workgroup the user
  can access), online unless named in `offline`, with the `features` set for them.

`respond` seals a response of the request's device (the platform device's identity; a final one answers the request's
whole chain, as the hub's `end_chain`), `script` lets the device answer
a new request at once, `opened` opens a request as the device does.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, cast

from agent_hub.requests import store as hub_requests
from agent_runner.crypto.encoding import body_json, canonical, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.wraps import cred_readers
from agent_runner.crypto.request import ENC_ALG, open_request, seal_response, verify_request

from ..hubfake import HubFake, Json, Request, now_ms_text
from . import telegram as telegram_fake

KINDS = (
    "github.connect",
    "claude.login",
    "program.login",
    "credential.check",
    "mailbox.check",
    "vnc.open",
    "mac.restore",
    "process.profile",
    "terminal.attach",
    "browser.operate",
    "telegram.link",
    "telegram.message",
    "model.check",
)
ACTIVE = ("pending", "delivered")
LINK = "telegram.link"
MESSAGE = "telegram.message"
LIFETIME: Mapping[str, timedelta] = hub_requests.TTL_BY_KIND
"""The kinds that live another time than `TTL` (03-api.md section 4.10): the hub's own table (`terminal.attach` 12 h,
`telegram.link` the pairing window), the runner keeps the same (`agent_runner.requests.service.EXPIRY_BY_KIND`)."""
DEFAULT_LIFETIME = hub_requests.TTL
"""Every other kind: the hub's 15 minutes."""
NO_ORCHESTRATOR = {"reason": "no_orchestrator"}
"""`detail` of the hub's `409 conflict` for a `telegram.message` while no device serves the user's channel."""


@dataclass
class Relay:
    requests: dict[str, Json] = field(default_factory=dict)
    offline: set[str] = field(default_factory=set)
    script: dict[str, list[list[tuple[object, bool]]]] = field(default_factory=dict)
    """Per kind, the answers the device gives at once to the next requests of that kind (one list per request); a
    callable answer is called with the opened request body."""
    features: dict[str, list[str]] = field(default_factory=dict)
    """The features a device announced (`GET /v1/me/devices` lists them; a device without an entry lists none)."""


def relay(hub: HubFake) -> Relay:
    found = getattr(hub, "stage_b_relay", None)
    if found is None:
        found = Relay()
        setattr(hub, "stage_b_relay", found)  # noqa: B010
    return cast(Relay, found)


def respond(hub: HubFake, request: str, body: object, *, final: bool = False, sign_with: str | None = None) -> None:
    """A response of the request's device (or, to forge one, of the device `sign_with`)."""
    stored = relay(hub).requests[request]
    device = hub.platform_devices[sign_with or stored["device_id"]]
    user = hub.users[stored["user"]]
    header = {
        "v": 1,
        "id": uuid7(),
        "user": user.id,
        "device": stored["device_id"],
        "kind": stored["kind"],
        "in_reply_to": request,
        "seq": len(stored["responses"]) + 1,
        "final": final,
        "ts": now_ms_text(),
        "enc_alg": ENC_ALG,
    }
    envelope = seal_response(header, user.identity.kem_public(), body_json(body), device.sig)
    stored["responses"].append({"seq": header["seq"], "envelope": envelope, "created_at": now_ms_text()})
    shown = stored.get("picture")
    if shown is not None and shown["after_seq"] + 1 < header["seq"]:  # the hub keeps it only until the next step
        stored["picture"] = None
    stored["state"] = "answered" if final else "delivered"
    if final:  # a final response to any request of a chain answers the whole chain, as the hub does
        root = stored["follows"] or request
        for other in relay(hub).requests.values():
            if other["request_id"] == root or other["follows"] == root:
                other["state"] = "answered"


@dataclass(frozen=True)
class Picture:
    """A scripted picture of a check for humans: into the hub's relay, not a response (`relay_picture`)."""

    frame: int
    image: Json


def relay_picture(
    hub: HubFake, request: str, body: object, *, frame: int, seq: int | None = None, final: bool = False
) -> None:
    """The picture of a check for humans into the hub's relay as the runner posts it (`POST
    /v1/device/requests/{id}/picture`, `agent_hub.requests.store.post_picture`; ADR-100 amendment of 2026-12-12): a
    response envelope of the request's device with `seq` = `frame` (or, to forge one, `seq`) and `final`; the view
    names the newest one while its `verify` is the newest response."""
    stored = relay(hub).requests[request]
    device = hub.platform_devices[stored["device_id"]]
    user = hub.users[stored["user"]]
    header = {
        "v": 1,
        "id": uuid7(),
        "user": user.id,
        "device": stored["device_id"],
        "kind": stored["kind"],
        "in_reply_to": request,
        "seq": frame if seq is None else seq,
        "final": final,
        "ts": now_ms_text(),
        "enc_alg": ENC_ALG,
    }
    envelope = seal_response(header, user.identity.kem_public(), body_json(body), device.sig)
    stored["picture"] = {"frame": frame, "envelope": envelope, "after_seq": len(stored["responses"])}


def verify(hub: HubFake, request: str, frame: int, image: Json) -> None:
    """A check for humans as the runner answers it: the picture into the relay, then the response `verify {frame}`."""
    relay_picture(hub, request, {"frame": frame, "image": image}, frame=frame)
    respond(hub, request, {"step": "verify", "frame": frame})


def opened(hub: HubFake, request: str) -> object:
    """The body of a request as its device opens it."""
    stored = relay(hub).requests[request]
    user = hub.users[stored["user"]]
    return parse_json(
        open_request(hub.platform_devices[stored["device_id"]].kem, stored["envelope"], user.identity.sig_public())
    )


def newest_main_device(hub: HubFake, user: str) -> str | None:
    """The device of the newest main session of the user's hosted orchestrator as the hub names it
    (`agent_hub.agents.hosted.newest_main_device`; here the `orchestrator` the Telegram fake answers), None without."""
    hosted = telegram_fake.state(hub).hosted.get(user)
    session = hosted.get("session") if isinstance(hosted, dict) else None
    return cast(str | None, session.get("device_id")) if isinstance(session, dict) else None


def eligible(hub: HubFake, user: str) -> list[Json]:
    rows = []
    for org in hub.orgs.values():
        state = org.log.state
        if state.member(user) is None:
            continue
        skip = hub.platform_state().excluded(state)
        for device in sorted(cred_readers([state], user, skip) - {user}):
            wgs = [wg for wg in state.device_wgs(device) if state.wg_access(user, wg) is not None]
            online = device not in relay(hub).offline
            rows.append(
                {
                    "device_id": device,
                    "kind": "platform",
                    "org_id": org.id,
                    "wg_ids": wgs,
                    "online": online,
                    "last_seen_at": None,
                    **({"features": relay(hub).features[device]} if device in relay(hub).features else {}),
                }
            )
    return rows


def install(hub: HubFake) -> None:
    found = relay(hub)
    original_devices = hub.r_devices

    def devices(request: Request, body: Any) -> tuple[int, Any]:
        if request.user in hub.devices:
            return original_devices(request, body)
        return 200, {"devices": eligible(hub, cast(str, request.user))}

    def create(request: Request, body: Any) -> tuple[int, Any]:  # noqa: PLR0911, PLR0912
        if not isinstance(body, dict) or set(body) - {"org_id", "slot"} != {"envelope"}:
            return 400, {"error": "request_invalid"}
        user = hub.users[cast(str, request.user)]
        envelope = body["envelope"]
        header = verify_request(envelope, user.identity.sig_public())
        if header["user"] != user.id:
            return 403, {"error": "forbidden"}
        org = body.get("org_id")
        if org is not None and (
            header["kind"] != "github.connect" or org not in hub.orgs or not hub.orgs[org].log.state.is_admin(user.id)
        ):
            return 403, {"error": "forbidden"}
        if header["kind"] not in KINDS:
            return 400, {"error": "header_invalid"}
        known = found.requests.get(cast(str, header["id"]))
        if known is not None:
            if canonical(known["envelope"]) != canonical(envelope):
                return 409, {"error": "id_conflict"}
            return 200, {"request_id": header["id"], "state": known["state"], "replayed": True}
        follows = header["follows"]
        if follows:
            original = found.requests.get(cast(str, follows))
            place = (user.id, header["device"], header["kind"])
            if (
                original is None
                or (original["user"], original["device_id"], original["kind"]) != place
                or original["follows"]
                or original["state"] not in ACTIVE
            ):
                return 400, {"error": "params_invalid"}
        if header["device"] not in {row["device_id"] for row in eligible(hub, user.id)}:
            return 403, {"error": "device_not_assigned"}
        link, message = header["kind"] == LINK, header["kind"] == MESSAGE
        if message and (follows or newest_main_device(hub, user.id) is None):
            # a `telegram.message` (ADR-5556) is one request; without a serving device nothing can carry it
            wrong = {"error": "request_invalid"} if follows else {"error": "conflict", "detail": NO_ORCHESTRATOR}
            return (400 if follows else 409), wrong
        if (link or message) and header["device"] != newest_main_device(hub, user.id):
            return 403, {"error": "device_not_assigned"}  # only the device of the hub's newest main session
        announced = found.features.get(cast(str, header["device"]))
        if link and announced is not None and "telegram" not in announced:
            # a runner without the Telegram bridge (`features.TELEGRAM`); a device without an entry stands for a
            # current runner, as for the tests before the gate
            return 409, {"error": "peer_outdated", "detail": {"devices": [header["device"]]}}
        if not follows and not message:  # every `telegram.message` is a slot of its own: none replaces another
            for other in found.requests.values():
                # one open root per device, kind and slot; a `telegram.link` is one per user on any device
                mine = (other["user"], other["kind"]) == (user.id, header["kind"])
                here = link or (other["device_id"], other["slot"]) == (header["device"], body.get("slot"))
                if mine and here and other["state"] in ACTIVE and not other["follows"]:
                    other["state"] = "failed"
        found.requests[cast(str, header["id"])] = {
            "request_id": header["id"],
            "kind": header["kind"],
            "device_id": header["device"],
            "state": "pending",
            "created_at": now_ms_text(),
            "expires_at": now_ms_text(LIFETIME.get(header["kind"], DEFAULT_LIFETIME)),
            "responses": [],
            "envelope": envelope,
            "user": user.id,
            "follows": follows,
            "org_id": org,
            "slot": body.get("slot"),
        }
        answers = found.script.get(header["kind"])
        for answer, final in answers.pop(0) if answers else []:
            given = answer(opened(hub, cast(str, header["id"]))) if callable(answer) else answer
            if isinstance(given, Picture):
                verify(hub, cast(str, header["id"]), given.frame, given.image)
                continue
            respond(hub, cast(str, header["id"]), given, final=final)
        return 200, {"request_id": header["id"], "state": found.requests[cast(str, header["id"])]["state"]}

    def view(request: Request, body: Any, request_id: str) -> tuple[int, Any]:
        stored = found.requests.get(request_id)
        if stored is None or stored["user"] != request.user:
            return 404, {"error": "not_found"}
        keys = ("request_id", "kind", "device_id", "state", "created_at", "expires_at", "responses")
        shown = stored.get("picture") if stored["state"] in ACTIVE else None
        picture = None if shown is None else {"frame": shown["frame"], "envelope": shown["envelope"]}
        return 200, {**{key: stored[key] for key in keys}, "picture": picture}

    hub.override("r_devices", devices)
    hub.add_route("POST", r"/v1/device-requests", create)
    hub.add_route("GET", r"/v1/device-requests/(?P<request_id>[0-9a-f-]+)", view)
