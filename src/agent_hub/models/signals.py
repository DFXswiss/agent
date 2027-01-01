"""After-commit work of the models area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `access.pending` (no IDs): a committed request or device push wrote open rows of `hub.access_pending`; a thread of
  the notification worker of their own decides them right after the answer (`agent_hub.models.pending.drain`). Once the
  last of them is decided, it continues the tasks that waited for a login, once for all signals until then
  (`agent_hub.sessions.model_wake.on_access`, ADR-4686). The first decision of a session is none of them: whoever
  places it decides it (#4724).
- `session.login_refused` (`session_id`, `stopped_at`): the provider refused the login of a session, whose turn ended
  with it at that time; the notification worker tells the person who can renew it
  (`agent_hub.sessions.model_wake.on_refused`, ADR-4686).
- `access.candidate_rows` (`org`, `owner` or `platform`): a committed write moved prepared candidate lists; the
  notification worker builds them right after the answer (`agent_hub.models.candidate_rows.after_answer`, ADR-1963).

Both `access.pending` and `access.candidate_rows` also begin the next pass of the job `models.lists`, which computes the
stored model lists the change concerns again (`agent_hub.models.lists.on_personal`, `on_moved`, ADR-5092).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.models import candidate_rows, lists, pending
from agent_hub.sessions import model_wake
from agent_hub.sessions.transitions import LOGIN_REFUSED_SIGNAL

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    pending.SIGNAL: [pending.on_pending, model_wake.on_access, lists.on_personal],
    LOGIN_REFUSED_SIGNAL: [model_wake.on_refused],
    candidate_rows.SIGNAL: [candidate_rows.on_moved, lists.on_moved],
}
