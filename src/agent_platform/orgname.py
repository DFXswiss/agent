"""The name of an organization and of its default workgroup (twin of `web/src/core/org/orgname.ts`).

The default workgroup is named like its organization; the private organization of a registration and its default
workgroup are named "Privat <own display name>" (`orgs.private_name`). The names are `org.profile` and `wg.profile`
events of the org scope sealed with the org key; the hub cannot read them, so the client that writes a name keeps
them together:

- `org_rename`: the command `org rename --org ORG --name TEXT` (admins) writes a new `org.profile`; the default
  workgroup gets the new name in the same request while its name still follows the org's (`follows_org`). A name
  chosen on purpose stays.
- `ensure_names`: an org an admin opens (`org show`) gets the names `plan` asks for, once and without a question:
  a default workgroup still called by an earlier default name (`orgs.LEGACY_WG_NAMES`) is named like the org; a
  private org still called "Private"/"Privat" or "Privat <an earlier own name>" - after the founder changed the own
  display name - is named "Privat <own name>", together with its default workgroup while that still follows. Only
  the founder's opening names the private org (its signing key is `state.founder`); for another admin only the
  workgroup rule applies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.orgs import (
    LEGACY_PRIVATE_NAMES,
    LEGACY_WG_NAMES,
    display_name,
    private_name,
    profile_event,
    seal_epoch,
)
from agent_runner.crypto.log.state import ORG


def follows_org(wg_name: str | None, org_name: str | None) -> bool:
    """Whether the default workgroup's name still follows the organization's: the org name or an earlier default
    name."""
    return wg_name is not None and (wg_name == org_name or wg_name in LEGACY_WG_NAMES)


@dataclass(frozen=True)
class Plan:
    """The new names (None: unchanged)."""

    org: str | None = None
    wg: str | None = None


def plan(private: bool, org: str | None, wg: str | None, own_names: Sequence[str]) -> Plan:
    """The names an opening writes. `own_names`: the user's own display names in the org, oldest first (the newest
    is the current one)."""
    if private and own_names:
        target = private_name(own_names[-1])
        earlier = {private_name(name) for name in own_names} | LEGACY_PRIVATE_NAMES
        if org is not None and org in earlier:
            # the old org name is one of `earlier`, so a workgroup named like the org follows too
            follows = wg is not None and (wg in earlier or wg in LEGACY_WG_NAMES)
            return Plan(org=None if org == target else target, wg=target if follows and wg != target else None)
    if org is None or wg is None or wg not in LEGACY_WG_NAMES or wg == org:
        return Plan()
    return Plan(wg=org)


def _post(account: Account, org: str, events: list[tuple[str, dict[str, object], dict[str, str]]]) -> bool:
    """Seals the org-scope events with the current org key and sends them in one request; False without that key."""
    log = account.org_log(org)
    epoch = seal_epoch(log.state, ORG, org)
    key = account.keys(org).get((ORG, org, epoch))
    if key is None:
        return False
    sealed = [
        profile_event(account, org, key, kind, body, epoch=epoch, lh=log.head.seq, **extra)
        for kind, body, extra in events
    ]
    answer = account.call("POST", "/v1/events", {"events": [{"event": event} for event in sealed]})
    results = answer.get("results")
    if not isinstance(results, list) or len(results) != len(sealed):
        raise unverified("response_invalid")
    return True


def _events(org_name: str | None, wg: str, wg_name: str | None) -> list[tuple[str, dict[str, object], dict[str, str]]]:
    found: list[tuple[str, dict[str, object], dict[str, str]]] = []
    if org_name is not None:
        found.append(("org.profile", {"name": org_name}, {}))
    if wg_name is not None:
        found.append(("wg.profile", {"name": wg_name}, {"wg": wg}))
    return found


def org_rename(account: Account, org: str, name: str) -> dict[str, Any]:
    """A new name of the organization (admins); the default workgroup follows while its name follows the org's."""
    text = display_name(name)
    state = account.org_log(org).state
    if not state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    names = account.names(org)
    wg = state.default_wg
    current = names.workgroups.get(wg)
    renamed = follows_org(current, names.org) and current != text
    if not _post(account, org, _events(text, wg, text if renamed else None)):
        raise unverified("key_missing")
    wg_name = text if renamed else current
    return {"org_id": org, "name": text, "default_wg": wg, "default_wg_name": wg_name, "default_wg_renamed": renamed}


def ensure_names(account: Account, org: str) -> str:
    """Writes the names `plan` asks for when an admin opens `org`: `renamed`, `kept` (nothing to do), `not_admin` or
    `no_key` (the current org key is not held yet)."""
    state = account.org_log(org).state
    if not state.is_admin(account.user_id):
        return "not_admin"
    names = account.names(org)
    wg = state.default_wg
    # the private org is named after its founder: another admin's own names never name it (only the workgroup rule)
    me = state.member(account.user_id)
    founder = me is not None and me.sig == state.founder
    own = names.own_history.get(account.user_id, []) if founder else []
    found = plan(state.private, names.org, names.workgroups.get(wg), own)
    if found == Plan():
        return "kept"
    if not _post(account, org, _events(found.org, wg, found.wg)):
        return "no_key"
    return "renamed"
