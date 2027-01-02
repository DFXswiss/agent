"""The notification kinds of work management as an extension point (ADR-906 section 9; work package WM-16a).

"A kind comes with its data": the package whose data a kind tells of registers it as
`agent_hub/<area>/notification_kinds.py:KINDS`, a mapping from the kind's name to a `NotificationKind` (ADR-027
section 4: files are added, lists are never edited). The mechanism that writes a row of a registered kind is
`agent_hub.notifications.work.notify`; this module only holds the registry, so that `agent_hub.notifications.view`
can read it without importing the rules.

An entry names

- `preference`: the key of the person's preference for the kind (`work_notifications` of `PUT /v1/me/settings`,
  `agent_hub.notifications.preferences`); several kinds may share a key. A person who switched the key off gets no
  row of the kind;
- `detail`: the split of the row's content-free reference `ref` into the `detail` object of the API (as the kinds of
  `agent_hub.notifications.view`: checked IDs and words, None for a `ref` of another form);
- `collapse`: no further row of the kind is written for a recipient and task while an earlier one is unread (a task
  that changes often rings once);
- `feature`: the feature of `agent_hub.features.FEATURES` the kind belongs to; while it is off the mechanism writes
  no row of the kind (ADR-906 section 12, invariant 10), and the settings neither answer nor take its preference;
- `target`: where opening a row leads, from its organization and `ref`, for a kind that tells of no task. None: the
  row names its task, and opening it leads there (`view.target`);
- `named`: the `ref` holds names from outside, so one of another form than the contract admits is not answered
  (`view.reference`); the row keeps it.

A kind without a task is written by its own package and not by `work.notify`, whatever the feature says; the package
respects the stored preference (`branch.red` and `branch.green`, ADR-4979; `branch.expiring`, ADR-2852). The name of a
kind must also pass the check `notification_kind_check` of `hub.notification` (the kinds of ADR-906 section 9 are
admitted since migration `20261211180947_work_watchers`) and stand in `notification_kind` of
`contracts/api/objects.json` with the form of its `ref` and `detail`.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_hub.features import FEATURES, WORK_MANAGEMENT
from agent_hub.registry import ExtensionPoint, RegistryError, merge_mappings

NOTIFICATION_KINDS = ExtensionPoint("notification_kinds", "KINDS")
KIND_RE = re.compile(r"[a-z][a-z_]{0,30}\.[a-z][a-z_]{0,30}")
PREFERENCE_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
Detail = dict[str, Any]


@dataclass(frozen=True)
class NotificationKind:
    """One notification kind of work management (module docstring)."""

    preference: str
    detail: Callable[[str | None], Detail | None]
    collapse: bool = False
    feature: str = WORK_MANAGEMENT
    target: Callable[[str, str | None], Detail] | None = None
    named: bool = False


_lock = threading.Lock()
_state: dict[str, dict[str, NotificationKind]] = {}


def configure(found: Mapping[str, NotificationKind] | None = None) -> dict[str, NotificationKind]:
    """Set the kinds (None discovers `<area>/notification_kinds.py:KINDS`, areas in sorted order) and return them."""
    known = dict(merge_mappings(NOTIFICATION_KINDS) if found is None else found)
    for name, entry in known.items():
        if not isinstance(name, str) or KIND_RE.fullmatch(name) is None or not isinstance(entry, NotificationKind):
            raise RegistryError("notification_kinds.py KINDS must map kind names to NotificationKind entries")
        if PREFERENCE_RE.fullmatch(entry.preference) is None or entry.feature not in FEATURES:
            raise RegistryError(f"notification_kinds.py KINDS: {name} needs a preference key and a known feature")
    with _lock:
        _state["kinds"] = known
    return known


def registered() -> dict[str, NotificationKind]:
    """The registered kinds by name. The app discovers them when it is built (`agent_hub.app.create_app`); code that
    runs without an app discovers them on first use."""
    found = _state.get("kinds")
    return found if found is not None else configure()
