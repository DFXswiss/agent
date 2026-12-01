"""The name of an organization and of its default workgroup (twin of `web/src/core/org/orgname.ts`).

The default workgroup is named like its organization. The names are `org.profile` and `wg.profile` events of the org
scope sealed with the org key; the hub cannot read them, so the client that writes a name keeps the two together:

- `org_rename`: the command `org rename --org ORG --name TEXT` (admins) writes a new `org.profile`; the default
  workgroup gets the new name in the same request while its name is still the old name of the organization or one of
  the names earlier clients gave every default workgroup (`orgs.LEGACY_WG_NAMES`). A name chosen on purpose stays.
- `ensure_default_wg_name`: an org an admin opens (`org show`) whose default workgroup is still called by such an
  earlier name gets the organization's name for it, once and without a question (nothing is left to do afterwards).
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.orgs import LEGACY_WG_NAMES, display_name, profile_event, seal_epoch
from agent_runner.crypto.log.state import ORG


def follows_org(wg_name: str | None, org_name: str | None) -> bool:
    """Whether the default workgroup's name still follows the organization's: the old org name or an earlier default
    name."""
    return wg_name is not None and (wg_name == org_name or wg_name in LEGACY_WG_NAMES)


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


def org_rename(account: Account, org: str, name: str) -> dict[str, Any]:
    """A new name of the organization (admins); the default workgroup follows while its name follows the org's."""
    text = display_name(name)
    state = account.org_log(org).state
    if not state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    names = account.names(org)
    wg = state.default_wg
    events: list[tuple[str, dict[str, object], dict[str, str]]] = [("org.profile", {"name": text}, {})]
    current = names.workgroups.get(wg)
    renamed = follows_org(current, names.org) and current != text
    if renamed:
        events.append(("wg.profile", {"name": text}, {"wg": wg}))
    if not _post(account, org, events):
        raise unverified("key_missing")
    wg_name = text if renamed else current
    return {"org_id": org, "name": text, "default_wg": wg, "default_wg_name": wg_name, "default_wg_renamed": renamed}


def ensure_default_wg_name(account: Account, org: str) -> str:
    """Renames the default workgroup of `org` to the org's name if it still has an earlier default name: `renamed`,
    `kept` (nothing to do), `not_admin` or `no_key` (the current org key is not held yet)."""
    state = account.org_log(org).state
    if not state.is_admin(account.user_id):
        return "not_admin"
    names = account.names(org)
    wg_name = names.workgroups.get(state.default_wg)
    if names.org is None or wg_name not in LEGACY_WG_NAMES or wg_name == names.org:
        return "kept"
    if not _post(account, org, [("wg.profile", {"name": names.org}, {"wg": state.default_wg})]):
        return "no_key"
    return "renamed"
