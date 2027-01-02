"""After-commit work of the models area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `access.pending` (no IDs): a committed request or device push wrote open rows of `hub.access_pending`, or the job
  `models.access_pending` leaves the rest of a row to the worker (`agent_hub.models.pending.left_over`); a
  thread of the notification worker of their own decides them right after the answer
  (`agent_hub.models.pending.drain`). Once the last of them is decided, it continues the tasks that waited for a login,
  once for all signals until then (`agent_hub.sessions.model_wake.on_access`, ADR-4686). The first decision of a
  session is none of them: whoever places it decides it (#4724).
- `session.login_refused` (`session_id`, `stopped_at`): the provider refused the login of a session, whose turn ended
  with it at that time; the notification worker tells the person who can renew it
  (`agent_hub.sessions.model_wake.on_refused`, ADR-4686).
- `access.candidate_rows` (`org`, `owner` or `platform`): a committed write moved prepared candidate lists; the
  notification worker builds them right after the answer (`agent_hub.models.candidate_rows.after_answer`, ADR-1963).
- `models.lists_changed` (`user`, `org` or neither): a committed write of a record of model access names the rows of
  the stored model lists it concerns (`agent_hub.models.listnames.SIGNAL`, `lists.on_changed`, ADR-5092).

Both `access.pending` and `access.candidate_rows` also begin a pass of the jobs of the stored model lists, which
compute the lists the change concerns again at once (`agent_hub.models.lists.on_personal`, `on_moved`, ADR-5092). So
do the signals of a device, whose presence, state and announcement decide whether DFX access is there for its
organizations and which subscriptions they open (`DEVICE_SIGNALS`, `lists.on_device`): `device.presence`,
`device.renewed` (a new connection of a device that is still online, which may announce other features or another
runner version), `device.certified`, `device.decertified`, `device.pause`, `device.retired` and `wraps.stored` (a key
wrap stored for the device: with the key of an organization's records the device opens its subscriptions, which
decides whether a person's own login of the same account gives way there, `agent_hub.subscriptions.opening.places`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.models import candidate_rows, listnames, lists, pending
from agent_hub.sessions import model_wake
from agent_hub.sessions.transitions import LOGIN_REFUSED_SIGNAL

DEVICE_SIGNALS = (
    "device.presence",
    "device.renewed",
    "device.certified",
    "device.decertified",
    "device.pause",
    "device.retired",
    "wraps.stored",
)
"""The signals of a device after which the stored model lists of its organizations are computed again. The last one
is `agent_hub.device.wraps.WRAPS_SIGNAL`: a key wrap stored for the device."""

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    pending.SIGNAL: [pending.on_pending, model_wake.on_access, lists.on_personal],
    LOGIN_REFUSED_SIGNAL: [model_wake.on_refused],
    candidate_rows.SIGNAL: [candidate_rows.on_moved, lists.on_moved],
    listnames.SIGNAL: [lists.on_changed],
    **{name: [lists.on_device] for name in DEVICE_SIGNALS},
}
