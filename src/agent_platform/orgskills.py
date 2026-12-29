"""Organization skill sets: the source of the team's Claude Code skills (ADR-433 sections 1 and 6; twin of
`web/src/core/org-skills/skills.ts`).

The source is a `settings.skills` event of the organization's scope, sealed with the organization's current key and
signed by an admin (`POST /v1/events`, audited by the hub as `event.append`); header `ref` = the organization (its
source) or a workgroup (that workgroup's override). The newest verified event of a `ref` wins, also one whose key this
account does not hold (`unreadable`, as the runner keeps it); `source: null` removes it. There is no default: without
an admin's setting no session gets skills.

- `org skills show --org [--wg]`: the organization's source, the workgroup's override, the source a session of the
  workgroup uses, and the newest starts that recorded a skill set (the org audit's `session.skills` rows: commit SHA,
  number of skills or the error);
- `org skills set --org [--wg] --repo owner/name --ref <branch or SHA> --manifest <path>` (admins);
- `org skills clear --org [--wg]` (admins).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, post_event, pull, rows_of, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.inbox import audit_row
from agent_platform.orgs import find_org
from agent_platform.weblinks import task_url
from agent_runner.crypto.log.state import ORG

KIND = "settings.skills"
AUDIT_ACTION = "session.skills"
RECENT = 20
REPO_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
REF_RE = re.compile(r"(?!/)(?!.*//)(?!.*\.\.)(?!.*@\{)[A-Za-z0-9._/-]{1,255}(?<![./])")
SEGMENT_BAD = re.compile(r"[\x00-\x1f\x7f\\]")


def manifest_ok(path: str) -> bool:
    """A repository-relative path of plain segments and printable ASCII, none in a dot directory
    (`contracts/events/objects.json` `skill_manifest_path`, ADR-433 section 1; `skills.manifest.manifest_path_ok`)."""
    if not path or len(path) > 255 or SEGMENT_BAD.search(path) or not all(" " <= char <= "~" for char in path):
        return False
    return all(seg and not seg.startswith(".") for seg in path.split("/"))


def source_of(body: object) -> dict[str, str] | bool | None:
    """The source of a body: the source, None for `source: null`, False for a body outside the contract."""
    if not isinstance(body, dict) or set(body) != {"source"}:
        return False
    source = body["source"]
    if source is None:
        return None
    if not isinstance(source, dict) or set(source) != {"repo", "ref", "manifest"}:
        return False
    repo, ref, path = source["repo"], source["ref"], source["manifest"]
    if not all(isinstance(value, str) for value in (repo, ref, path)):
        return False
    if not REPO_RE.fullmatch(repo) or not REF_RE.fullmatch(ref) or not manifest_ok(path):
        return False
    return {"repo": repo, "ref": ref, "manifest": path}


def _place(account: Account, org: str, wg: str | None) -> tuple[str, str]:
    """The organization and the target (`ref`): the organization itself or one of its workgroups."""
    org = uuid_argument(org)
    if wg is None:
        return org, org
    if find_org(account, uuid_argument(wg)) != org:
        raise PlatformError("invalid_argument", reason="wg_not_in_org")
    return org, wg


def settings(account: Account, org: str) -> tuple[dict[str, dict[str, Any]], int]:
    """The newest verified setting per target `{status: set|removed|invalid|unreadable, seq, source, author}`, and the
    number of events that did not verify. An event whose key this account does not hold is `unreadable`: it may name
    a source, and a device without its key fails the starts of its target (`settings_unreadable`), so it is never
    passed over for an older setting."""
    items, _last = pull(account, org, {"kinds": KIND})
    events, skipped = open_all(account, org, (ORG, org), items)
    found: dict[str, dict[str, Any]] = {}
    for event in sorted(events, key=lambda item: int(item["seq"])):
        if event.get("kind") != KIND:
            continue
        source = False if event.get("locked") else source_of(event.get("body"))
        status = (
            "unreadable"
            if event.get("locked")
            else "invalid"
            if source is False
            else "removed"
            if source is None
            else "set"
        )
        found[str(event["ref"])] = {
            "status": status,
            "seq": event["seq"],
            "source": source if isinstance(source, dict) else None,
            "author": event["author"],
            "setting": event["id"],
        }
    return found, skipped


def recent(account: Account, org: str, wg: str | None) -> list[dict[str, Any]]:
    """The newest `RECENT` `session.skills` rows of the org audit (of the workgroup with `wg`). A page may hold fewer
    rows than asked for, even none, and still name the next one (`agent_hub.audit.walk`), so it reads on along
    `next_before`; a cursor that is no text or repeats is `response_invalid`."""
    query = {"action": AUDIT_ACTION, "limit": str(RECENT), **({"wg": wg} if wg is not None else {})}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    while True:
        answer = account.call("GET", f"/v1/orgs/{segment(org)}/audit?{urlencode(query)}")
        rows += [row for row in rows_of(answer, "rows") if audit_row(row) and row.get("action") == AUDIT_ACTION]
        cursor = answer.get("next_before")
        if cursor is None or len(rows) >= RECENT:
            break
        if not isinstance(cursor, str) or cursor in seen:
            raise unverified("response_invalid")
        seen.add(cursor)
        query["before"] = cursor
    return [
        {
            "at": row["at"],
            "task_id": row.get("task_id"),
            "url": task_url(account, org, row.get("task_id")),  # the task's page (`agent_platform.weblinks`)
            "session_id": row.get("session_id"),
            "result": row["result"],
            **{name: row["detail"].get(name) for name in ("outcome", "origin", "sha", "skills", "error")},
        }
        for row in rows[:RECENT]
    ]


def _used(found: dict[str, dict[str, Any]], org: str, wg: str | None) -> dict[str, Any] | None:
    """The setting a session of `wg` uses: the workgroup's override, else the organization's, else none."""
    for origin, setting in (("wg", None if wg is None else found.get(wg)), ("org", found.get(org))):
        if setting is not None and setting["status"] != "removed":
            return {"origin": origin, **setting}
    return None


def show(account: Account, org: str, wg: str | None) -> dict[str, Any]:
    """The organization's source, the workgroup's override and the source a session uses (module docstring)."""
    org, target = _place(account, org, wg)
    found, skipped = settings(account, org)
    org_setting = found.get(org)
    override = found.get(target) if wg is not None else None
    used = _used(found, org, target if wg is not None else None)
    return {
        "org_id": org,
        "wg_id": wg,
        "org_source": org_setting,
        "wg_override": override,
        "used": used,
        "admin": account.org_log(org).state.is_admin(account.user_id),
        "recent": recent(account, org, wg),
        "unverified": skipped,
    }


def save(account: Account, org: str, wg: str | None, source: dict[str, str] | None) -> dict[str, Any]:
    """Seal and send a new setting (`not_admin` for anybody but an admin)."""
    org, target = _place(account, org, wg)
    if not account.org_log(org).state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    seq = post_event(account, seal(account, org, (ORG, org), KIND, {"source": source}, ref=target))
    return {"org_id": org, "wg_id": wg, "status": "removed" if source is None else "set", "seq": seq, "source": source}


def checked(repo: str, ref: str, manifest: str) -> dict[str, str]:
    """The arguments of `set` as a source (`invalid_argument` with the field otherwise)."""
    source = {"repo": repo.strip(), "ref": ref.strip(), "manifest": manifest.strip()}
    if not REPO_RE.fullmatch(source["repo"]):
        raise PlatformError("invalid_argument", reason="repo_invalid")
    if not REF_RE.fullmatch(source["ref"]):
        raise PlatformError("invalid_argument", reason="ref_invalid")
    if not manifest_ok(source["manifest"]):
        raise PlatformError("invalid_argument", reason="manifest_invalid")
    return source


# --- commands ---


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return show(account, args.org, args.wg)


def _set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return save(account, args.org, args.wg, checked(args.repo, args.ref, args.manifest))


def _clear(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return save(account, args.org, args.wg, None)


def register(tree: Tree) -> None:
    organizations = tree.group("org", "organizations")
    group = tree.group("skills", "the organization's Claude Code skills (ADR-433)", parent=organizations)
    sub = tree.command(
        group,
        "show",
        _show,
        "the skill source of the organization or a workgroup, and the newest starts",
        example="agent-platform org skills show --org <org_id> [--wg <wg_id>]",
        words="skills fähigkeiten regeln team quelle source manifest",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg")
    sub = tree.command(
        group,
        "set",
        _set,
        "name the skill source of the organization or a workgroup (admins)",
        writes=True,
        example=(
            "agent-platform org skills set --org <org_id> [--wg <wg_id>] --repo example-org/team-skills"
            " --ref main --manifest skills.json"
        ),
        words="skills fähigkeiten setzen quelle repository branch commit manifest",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg")
    sub.add_argument("--repo", required=True, help="owner/name of the GitHub repository")
    sub.add_argument("--ref", required=True, help="a branch or a full commit SHA")
    sub.add_argument("--manifest", required=True, help="the repository-relative path of the manifest")
    sub = tree.command(
        group,
        "clear",
        _clear,
        "remove the skill source of the organization or a workgroup's override (admins)",
        writes=True,
        example="agent-platform org skills clear --org <org_id> [--wg <wg_id>]",
        words="skills fähigkeiten entfernen löschen remove",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg")
