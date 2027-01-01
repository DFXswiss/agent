"""The sections `model_fallback`, `dfx_keys` and `dfx_key_held` of `GET /v1/device/state` (ADR-081, KOR-50; ADR-027
section 4 `<area>/device_state.py:SECTION`).

- `model_fallback: {api: 6, retry, child_login}` for every active device: this hub accepts the items `operator_quota`,
  `dfx_key_*`, the field `limited` of `quota`, the wait of `session_transition` and the audit action
  `session.model_switched` (1),
  with the causes `renewed` and `model_unavailable` (2, HOT-26), the cause `github_quota` of `session_wait` (3, HOT-52)
  and its cause `model_retry` (4, FIX-02 amendment 2026-12-11: when the platform continues a turn a model error ended)
  and `retry_after` of a `429` in `access_observation`, and `record_version` of a `401`, `403` or `402` in
  `access_observation` (5, the amendment of 2026-12-14 of ADR-818 section 6), and sends `retry`, the schedule of the
  continuations after a refusal of the model provider (6, ADR-4686, `agent_hub.models.refusals`);
  a runner sends them only when it sees the field and version (the per-session `fallback` and `model_consent` come
  with `sessions`). `child_login: {backoff_s}` orders the continuations of a subagent's turn a refused login ended
  (contracts/changes/CHILD-LOGIN-RETRY.md): the hub decides that schedule and the device carries it out (KONZEPT E-76,
  ADR-820 section 4). A renewal of a subscription revokes the former access token at once, so such a turn goes on once
  the new token or another access is there; after the last wait the subagent fails. A runner that knows `retry` follows
  that schedule for a refused login as well and reads `child_login` only from a hub that sends none.
- `dfx_keys` only for the elected issuer (`agent_hub.models.dfx.issuer_state`, headroom capped by
  `AGENT_HUB_DFX_KEY_HEADROOM_USD`).
- `dfx_key_held` for every org device: the sealed key of each organization it holds one for.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.db.kept import Read
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.models import dfx, refusals

API = 6
CHILD_LOGIN_BACKOFF_S = (10, 180, 600)
"""Seconds before each continuation of a subagent's turn a refused login ended; one continuation per wait. For a runner
that does not know `retry` (ADR-4686)."""


def fallback() -> dict[str, Any]:
    """The field `model_fallback`, the same for every device."""
    return {"api": API, "retry": refusals.body(), "child_login": {"backoff_s": list(CHILD_LOGIN_BACKOFF_S)}}


def _platform(request: StateRequest) -> bool:
    """The device's kind from the request's one read of its row (`StateRequest.device`, as `dfx.platform_device`)."""
    found = request.device()
    return found is not None and found.kind == dfx.PLATFORM


def lists(request: StateRequest) -> tuple[Read, ...]:
    """The read of `dfx_key_held`, for the devices that have the field."""
    return () if _platform(request) else (dfx.held_read(request.device_id),)


def provide(request: StateRequest) -> Mapping[str, Any]:
    connection, device, now = request.connection, request.device_id, request.now
    elected = dfx.issuer(connection, now, request.config.device_online_seconds)
    keys = dfx.issuer_state(connection, now, request.config.dfx_key_headroom_usd) if elected == device else OMIT
    held = OMIT if _platform(request) else dfx.held(connection, device)
    return {"model_fallback": fallback(), "dfx_keys": keys, "dfx_key_held": held}


def ahead(request: StateRequest) -> tuple[Read, ...]:
    """The read of the elected issuer."""
    return (dfx.issuer_read(request.now, request.config.device_online_seconds),)


SECTION = Section(("model_fallback", "dfx_keys", "dfx_key_held"), provide, lists, ahead)
