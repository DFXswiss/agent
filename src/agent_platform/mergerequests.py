"""Merge requests, merge grants and the merge freeze in the agent tool (ADR-1660 of the hub-only merge series, the
client side in contracts/changes/HUB-MERGE-REQUESTS.md; the twin of the web client's merge views): `merge target|
request|list|show|cancel`, `merge grants|grant-set|grant-revoke|freeze` and `merge approvals|approve`.

The hub alone decides and carries out every merge (ADR-1433, ADR-1660). A person asks it to merge exactly one head of
one pull request; the tool never calls GitHub, never merges and computes no state, reason or right: it prints what the
hub answered (KONZEPT E-58).

- **The switch.** Every command asks the hub first (`features.merge_requests` of the signed `GET /v1/config`): while it
  is not true the command ends as `hub_refused` with `reason` `merge_requests_off`, before any other request.
- **The exact target.** `merge target` shows the pull request as the hub's own reader keeps it (ADR-1137,
  `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`): base, head, state and draft, never GitHub's. `merge request`
  reads it again and asks only when the `--base` and the full `--head` the person typed are exactly the hub's (else
  `hub_refused` with `reason` `stale_head` or `base_mismatch` and the hub's `base` and `head_sha`), when the pull
  request is open, and when a release base (`RELEASE_BASES`) is confirmed with `--release` and only then. The hub checks
  all of it again and pins the request to that head: a request never follows a new head.
- **Replays.** Every request carries an `idempotency_key` (`--key`, else a new one): the same person with the same key
  and the same target gets the first request back, so a repeated command never asks twice.
- **Refusals of the hub.** A `409 conflict` names its `reason` (`stale_head`, `base_mismatch`, `not_open`, `frozen`,
  `duplicate`, `idempotency_mismatch`), a `403 forbidden` its `reason` (`no_grant`) when the hub names one; every
  other refusal comes as it is (`mode_needs_instruction`, `not_found`, `request_invalid`).
- **Live progress.** `merge show --follow` reads the request again every `FOLLOW_SECONDS` until it ended or `--timeout`
  seconds passed; it reads the hub only, never GitHub.
- **Grants and freeze.** Who may set a grant or freeze merges is the hub's decision (ADR-1660: an admin of the
  organization, never a session); the tool refuses nothing on its own. The freeze holds no text.
- **Release approvals.** A merge into a release base needs two approvals with passkeys of exactly its head (ADR-1684):
  `merge approvals` shows the text a passkey signs and how many approvals count, as the hub counts them; `merge
  approve` hands the hub an armored signature a person's approval passkey made. The tool never signs and counts nothing.
- **Forms.** The fields the tool reads are checked; fields it does not know are kept as they came, so a later field
  of the hub breaks no client (the hub's contract: contracts/changes/ADR-1660.md).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls, pullstate
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7, uuid7

FEATURE = "merge_requests"
CONFIG = "/v1/config"
SWITCHED_OFF = "merge_requests_off"
RELEASE_BASES = frozenset({"staging", "main"})
"""The release bases of ADR-1660 section 1: a request into one needs `--release`, a grant for one `--release`."""


def is_release(base: object) -> bool:
    """`base` is a release base, compared in lower case as the hub compares it (`agent_hub.merging.is_release`)."""
    return isinstance(base, str) and base.lower() in RELEASE_BASES


LIVE = ("queued", "running")
ENDED = ("merged", "refused", "failed", "cancelled")
STATES = (*LIVE, *ENDED)
ACTORS = ("user", "hub")
ORIGINS = ("api", "auto_merge", "merge_order", "coordinator")
FOLLOW_SECONDS = 5.0
FOLLOW_DEFAULT = 600
FOLLOW_MAX = 3600
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
AUDIT_ACTION = "pr.merge_request"
HISTORY_ROWS = 200
"""The audit rows of one page of a history: the hub's most (`q_limit_list`)."""
HISTORY_PAGES = 5
"""The pages a history reads at most; beyond them it says `history_cut`."""
CONFLICT_REASONS = ("stale_head", "base_mismatch", "not_open", "frozen", "duplicate", "idempotency_mismatch")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{2,1364}")
"""A credential ID of an approval passkey in base64url without padding."""
APPROVAL_NAMESPACE = "dfx-release"
"""The namespace of a release approval (ADR-1684): the hub answers it with the text to sign."""
SIGNATURE_MAX = 16384
"""The longest armored signature the hub takes."""

SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock of `--follow` (tests replace them)."""


# --- the switch and the hub ---


def enabled(account: Account) -> bool:
    """Whether the hub has merge requests switched on: only its own `true` (module docstring)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


Work = Callable[[Account, Any, Context], dict[str, Any]]


def command(work: Work) -> Work:
    """A command's work that asks the switch once, before any other request of it."""

    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        if not enabled(account):
            raise PlatformError("hub_refused", reason=SWITCHED_OFF)
        return work(account, args, context)

    return run


def refusal(error: PlatformError) -> PlatformError:
    """A refusal of the hub in the tool's words (module docstring), else as it came."""
    code, detail, status = error.fields.get("hub_error"), error.detail, error.fields.get("status")
    reason = detail.get("reason")
    if code == "conflict" and reason in CONFLICT_REASONS:
        return PlatformError("hub_refused", hub_error=code, status=status, reason=reason)
    if code == "forbidden" and reason == "no_grant":
        return PlatformError("hub_refused", hub_error=code, status=status, reason=reason)
    return error


def call(account: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
    """One request to a merge route, its refusal in the tool's words (`refusal`)."""
    try:
        return account.call(method, path, body)
    except PlatformError as error:
        raise refusal(error) from None


# --- the forms the tool reads ---


def _is_time(value: object) -> bool:
    return isinstance(value, str) and TIME.fullmatch(value) is not None


def _is_code(value: object) -> bool:
    return isinstance(value, str) and CODE.fullmatch(value) is not None


def _is_id(value: object) -> bool:
    return isinstance(value, str) and is_uuid7(value)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _is_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= pulls.NUMBER_MAX


def _text(value: object, form: re.Pattern[str]) -> bool:
    return isinstance(value, str) and form.fullmatch(value) is not None


def request_of(answer: object) -> dict[str, Any]:
    """A merge request as the hub serves it (ADR-1660 section 2), else `response_invalid`: the pinned target, who asked
    from where, the state and its reason; the fields the tool does not read are kept."""
    if not isinstance(answer, dict):
        raise unverified("response_invalid")
    get = answer.get
    actor = get("actor_kind")
    ok = (
        _is_id(get("id"))
        and _text(get("repo"), REPO)
        and _is_number(get("number"))
        and _text(get("base"), BRANCH)
        and _is_sha(get("head_sha"))
        and actor in ACTORS
        # a person's request names the person, the hub's names none
        and (_is_id(get("actor_id")) if actor == "user" else get("actor_id") is None)
        and get("origin") in ORIGINS
        and get("state") in STATES
        and (get("reason") is None or _is_code(get("reason")))
        and isinstance(get("cancel_requested", False), bool)
        and _is_time(get("created_at"))
        and _is_time(get("updated_at"))
        and (get("merge_sha") is None or _is_sha(get("merge_sha")))
        # only a merged request names its merge commit
        and (get("merge_sha") is None or get("state") == "merged")
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def event_of(row: object) -> dict[str, Any]:
    """One transition of a request's decision history: an audit row `pr.merge_request` (ADR-1660 section 4,
    `contracts/audit/pr.merge_request.json`) as `{at, event, state, origin, reason, attempts, actor_kind, actor_id}`,
    else `response_invalid`."""
    if not isinstance(row, dict) or not isinstance(row.get("detail"), dict):
        raise unverified("response_invalid")
    detail, actor = row["detail"], row.get("actor_kind")
    ok = (
        _is_time(row.get("at"))
        and _is_code(actor)
        # a person's transition names the person
        and (_is_id(row.get("actor_id")) if actor == "user" else row.get("actor_id") is None or _is_id(row["actor_id"]))
        and _is_code(detail.get("event"))
        and detail.get("state") in STATES
        and detail.get("origin") in ORIGINS
        and (detail.get("reason") is None or _is_code(detail.get("reason")))
        and _is_count(detail.get("attempts"))
    )
    if not ok:
        raise unverified("response_invalid")
    return {
        "at": row["at"],
        "event": detail["event"],
        "state": detail["state"],
        "origin": detail["origin"],
        "reason": detail.get("reason"),
        "attempts": detail["attempts"],
        "actor_kind": actor,
        "actor_id": row.get("actor_id"),
    }


def grant_of(answer: object) -> dict[str, Any]:
    """A merge grant (ADR-1660 section 1), else `response_invalid`: one person, repository and base."""
    if not isinstance(answer, dict):
        raise unverified("response_invalid")
    get = answer.get
    base, release = get("base"), get("release")
    ok = (
        _is_id(get("id"))
        and _is_id(get("person_id"))
        and _text(get("repo"), REPO)
        and _text(base, BRANCH)
        and isinstance(release, bool)
        # a release grant names only a release base, and a release base needs a release grant
        and release == is_release(base)
        and (get("until") is None or _is_time(get("until")))
        and _is_id(get("set_by"))
        and _is_time(get("set_at"))
        and (get("revoked_by") is None or _is_id(get("revoked_by")))
        and (get("revoked_at") is None or _is_time(get("revoked_at")))
        and (get("revoked_by") is None) == (get("revoked_at") is None)
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


def freeze_of(answer: object) -> dict[str, Any]:
    """The merge freeze of an organization (ADR-1660 section 6), else `response_invalid`."""
    if not isinstance(answer, dict) or not isinstance(answer.get("frozen"), bool):
        raise unverified("response_invalid")
    get = answer.get
    if not (get("set_by") is None or _is_id(get("set_by"))) or not (get("set_at") is None or _is_time(get("set_at"))):
        raise unverified("response_invalid")
    return dict(answer)


def _list_of(answer: dict[str, Any], key: str, item: Callable[[object], dict[str, Any]]) -> list[dict[str, Any]]:
    found, cut = answer.get(key), answer.get("cut")
    if not isinstance(found, list) or not isinstance(cut, bool):
        raise unverified("response_invalid")
    return [item(entry) for entry in found]


# --- the work ---


def _wg(wg: str) -> str:
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument", reason="wg")
    return wg


def _requests(wg: str) -> str:
    return f"/v1/workgroups/{segment(_wg(wg))}/merge-requests"


def merge_target(account: Account, wg: str, ref: str) -> dict[str, Any]:
    """The pull request as the hub's reader keeps it: what a person confirms (module docstring, "The exact target")."""
    repo, number = pulls.parse_ref(ref)
    org = find_org(account, _wg(wg))
    row = pullstate.Hub(account).row(org, repo, number)
    if row is None:
        raise PlatformError("hub_refused", hub_error="not_found", reason="not_kept")
    base, read_at = row.get("base"), row.get("read_at")
    if not _text(base, BRANCH) or not _is_sha(row.get("head_sha")) or not (read_at is None or _is_time(read_at)):
        raise unverified("response_invalid")
    return {
        "repo": row["repo"],
        "number": number,
        "base": base,
        "head_sha": row["head_sha"],
        "state": row["state"],
        "draft": row["draft"],
        "read_at": read_at,
        "release": is_release(base),
    }


def merge_request(
    account: Account, wg: str, ref: str, *, base: str, head: str, release: bool, key: str | None
) -> dict[str, Any]:
    """Ask the hub to merge exactly `head` of the pull request into `base` (module docstring, "The exact target")."""
    if BRANCH.fullmatch(base) is None:
        raise PlatformError("invalid_argument", reason="base")
    if SHA.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    if key is not None and KEY.fullmatch(key) is None:
        raise PlatformError("invalid_argument", reason="key")
    if is_release(base) != release:
        raise PlatformError("invalid_argument", reason="release_unconfirmed" if not release else "release_mismatch")
    target = merge_target(account, wg, ref)
    if target["base"] != base:
        raise PlatformError("hub_refused", reason="base_mismatch", base=target["base"], head_sha=target["head_sha"])
    if target["head_sha"] != head:
        raise PlatformError("hub_refused", reason="stale_head", base=target["base"], head_sha=target["head_sha"])
    if target["state"] != "open":
        raise PlatformError("hub_refused", reason="not_open")
    chosen = key or uuid7()
    body = {
        "repo": target["repo"],
        "number": target["number"],
        "base": base,
        "head_sha": head,
        "idempotency_key": chosen,
    }
    answer = call(account, "POST", _requests(wg), body)
    found = request_of(answer.get("request", answer))
    if (found["repo"].lower(), found["number"], found["base"], found["head_sha"]) != (
        target["repo"].lower(),
        target["number"],
        base,
        head,
    ):
        raise unverified("response_invalid")
    return {"wg_id": wg, "idempotency_key": chosen, "request": found}


def merge_list(account: Account, wg: str) -> dict[str, Any]:
    """Every live request of the workgroup and its newest ended ones, newest first (ADR-1660 section 2)."""
    answer = call(account, "GET", _requests(wg))
    return {"wg_id": wg, "requests": _list_of(answer, "requests", request_of), "cut": answer["cut"]}


def _listed(account: Account, wg: str, request: str) -> dict[str, Any]:
    """The request from the workgroup's list (ADR-1660 has no route of one request); `not_found` without it."""
    listed = [item for item in merge_list(account, wg)["requests"] if item["id"] == request]
    if not listed:
        raise PlatformError("hub_refused", hub_error="not_found", reason="request_not_listed")
    found: dict[str, Any] = listed[0]
    return found


def _history(account: Account, wg: str, request: dict[str, Any]) -> dict[str, Any]:
    """The decision history of a request, oldest first: the audit rows `pr.merge_request` of the workgroup since the
    request was created that name it (`GET /v1/orgs/{org}/audit?action=&wg=&from=`, the audit the hub writes for every
    transition), page by page along `next_before`, at most `HISTORY_PAGES` pages; `history_cut` says when older rows of
    the window were left out. A refusal of the audit (a reader without the right) gives no history and its code as
    `history_refused`; the request itself stays shown."""
    org = find_org(account, wg)
    rows: list[Any] = []
    before: str | None = None
    for _page in range(HISTORY_PAGES):
        query = {"action": AUDIT_ACTION, "wg": wg, "from": request["created_at"], "limit": HISTORY_ROWS}
        if before is not None:
            query["before"] = before
        try:
            answer = account.call("GET", f"/v1/orgs/{segment(org)}/audit?{urlencode(query)}")
        except PlatformError as error:
            code = error.fields.get("hub_error")
            if error.code != "hub_refused" or code not in ("forbidden", "not_found"):
                raise
            return {"history": None, "history_refused": str(code)}
        page, after = answer.get("rows"), answer.get("next_before")
        if not isinstance(page, list) or not (after is None or (isinstance(after, str) and 0 < len(after) <= 256)):
            raise unverified("response_invalid")
        rows.extend(page)
        before = after
        if before is None:
            break
    mine = [row for row in rows if isinstance(row, dict) and row.get("target_id") == request["id"]]
    if not all(row.get("action") == AUDIT_ACTION for row in mine):
        raise unverified("response_invalid")
    events = sorted((event_of(row) for row in mine), key=lambda item: str(item["at"]))
    return {"history": events, "history_cut": before is not None}


def _shown(account: Account, wg: str, request: str, *, history: bool = True) -> dict[str, Any]:
    if not is_uuid7(request):
        raise PlatformError("invalid_argument", reason="request")
    found = _listed(account, _wg(wg), request)
    if not history:
        return {"wg_id": wg, "request": found}
    return {"wg_id": wg, "request": found, **_history(account, wg, found)}


def merge_show(account: Account, wg: str, request: str, *, follow: bool, timeout: int | None) -> dict[str, Any]:
    """The request with its decision history; with `follow` read again until it ended or `timeout` passed."""
    limit = FOLLOW_DEFAULT if timeout is None else timeout
    if not 1 <= limit <= FOLLOW_MAX or (timeout is not None and not follow):
        raise PlatformError("invalid_argument", reason="timeout")
    if not follow:
        return _shown(account, wg, request)
    shown = _shown(account, wg, request, history=False)
    ends = CLOCK() + limit
    seen = [shown["request"]["state"]]
    while shown["request"]["state"] in LIVE and CLOCK() < ends:
        SLEEP(FOLLOW_SECONDS)
        shown = _shown(account, wg, request, history=False)
        if shown["request"]["state"] != seen[-1]:
            seen.append(shown["request"]["state"])
    # the history once, when following ended
    shown = {**shown, **_history(account, wg, shown["request"])}
    return {**shown, "followed": seen, "ended": shown["request"]["state"] in ENDED}


def merge_cancel(account: Account, wg: str, request: str) -> dict[str, Any]:
    """Cancel a request: a queued one at once, a running one before its write (`cancel_requested`); the requester or
    an admin, as the hub decides."""
    if not is_uuid7(request):
        raise PlatformError("invalid_argument", reason="request")
    answer = call(account, "POST", f"{_requests(wg)}/{segment(request)}/cancel", {})
    return {"wg_id": wg, "request": request_of(answer.get("request", answer))}


def _grants(wg: str) -> str:
    return f"/v1/workgroups/{segment(_wg(wg))}/merge-grants"


def merge_grants(account: Account, wg: str) -> dict[str, Any]:
    """The workgroup's merge grants: every live one and the newest revoked ones."""
    answer = call(account, "GET", _grants(wg))
    return {"wg_id": wg, "grants": _list_of(answer, "grants", grant_of), "cut": answer["cut"]}


def merge_grant_set(
    account: Account, wg: str, *, person: str, repo: str, base: str, release: bool, until: str | None
) -> dict[str, Any]:
    """Grant one person merge requests of one repository into one base (ADR-1660 section 1)."""
    if not is_uuid7(person):
        raise PlatformError("invalid_argument", reason="person")
    if REPO.fullmatch(repo) is None:
        raise PlatformError("invalid_argument", reason="repo")
    if BRANCH.fullmatch(base) is None:
        raise PlatformError("invalid_argument", reason="base")
    if is_release(base) != release:
        raise PlatformError("invalid_argument", reason="release_unconfirmed" if not release else "release_mismatch")
    if until is not None and TIME.fullmatch(until) is None:
        raise PlatformError("invalid_argument", reason="until")
    body: dict[str, Any] = {"person_id": person, "repo": repo.lower(), "base": base, "release": release}
    if until is not None:
        body["until"] = until
    answer = call(account, "POST", _grants(wg), body)
    return {"wg_id": wg, "grant": grant_of(answer.get("grant", answer))}


def merge_grant_revoke(account: Account, wg: str, grant: str) -> dict[str, Any]:
    """Revoke a grant; a grant is revoked, never deleted (rule E-66), and a queued request it covered is refused."""
    if not is_uuid7(grant):
        raise PlatformError("invalid_argument", reason="grant")
    answer = call(account, "POST", f"{_grants(wg)}/{segment(grant)}/revoke", {})
    return {"wg_id": wg, "grant": grant_of(answer.get("grant", answer))}


def _approvals(wg: str) -> str:
    return f"/v1/workgroups/{segment(_wg(wg))}/release-approvals"


def approval_of(answer: object) -> dict[str, Any]:
    """A release approval (ADR-1684), else `response_invalid`: one passkey's approval of one head into a release
    base."""
    if not isinstance(answer, dict):
        raise unverified("response_invalid")
    get = answer.get
    ok = (
        _is_id(get("id"))
        and _text(get("repo"), REPO)
        and _is_number(get("number"))
        and is_release(get("base"))
        and _is_sha(get("head_sha"))
        and _text(get("credential_id"), CREDENTIAL)
        and _is_id(get("approved_by"))
        and _is_time(get("created_at"))
        and isinstance(get("counts", False), bool)
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


def _counted(answer: dict[str, Any]) -> tuple[int, int]:
    found, needed = answer.get("valid"), answer.get("required")
    if not isinstance(found, int) or not isinstance(needed, int) or not (_is_count(found) and _is_count(needed)):
        raise unverified("response_invalid")
    return found, needed


def merge_approvals(account: Account, wg: str, ref: str) -> dict[str, Any]:
    """The release approvals of the current head of a pull request as the hub keeps them (ADR-1684): the text an
    approval signs, the approvals of that head and how many count; the hub counts, the tool computes nothing."""
    repo, number = pulls.parse_ref(ref)
    answer = call(account, "GET", f"{_approvals(wg)}?{urlencode({'repo': repo, 'number': number})}")
    message, base = answer.get("message"), answer.get("base")
    if answer.get("namespace") != APPROVAL_NAMESPACE or not isinstance(message, str) or not _text(base, BRANCH):
        raise unverified("response_invalid")
    if not _is_sha(answer.get("head_sha")):
        raise unverified("response_invalid")
    found, needed = _counted(answer)
    return {
        "wg_id": wg,
        "repo": answer.get("repo"),
        "number": number,
        "base": base,
        "head_sha": answer["head_sha"],
        "namespace": APPROVAL_NAMESPACE,
        "message": message,
        "approvals": _list_of(answer, "approvals", approval_of),
        "cut": answer["cut"],
        "valid": found,
        "required": needed,
    }


def merge_approve(
    account: Account, wg: str, ref: str, *, base: str, head: str, credential: str, signature: str
) -> dict[str, Any]:
    """Hand the hub one passkey approval of exactly `head` of the pull request into the release base `base`
    (ADR-1684): `signature` is the armored SSHSIG a person's approval passkey made over the text `merge approvals`
    shows; the tool never signs and the hub verifies."""
    if not is_release(base) or BRANCH.fullmatch(base) is None:
        raise PlatformError("invalid_argument", reason="base")
    if SHA.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    if CREDENTIAL.fullmatch(credential) is None:
        raise PlatformError("invalid_argument", reason="credential")
    if not 0 < len(signature) <= SIGNATURE_MAX:
        raise PlatformError("invalid_argument", reason="signature")
    repo, number = pulls.parse_ref(ref)
    body = {
        "repo": repo,
        "number": number,
        "base": base,
        "head_sha": head,
        "credential_id": credential,
        "signature": signature,
    }
    answer = call(account, "POST", _approvals(wg), body)
    approval = approval_of(answer.get("approval"))
    if (approval["repo"].lower(), approval["number"], approval["base"], approval["head_sha"]) != (
        repo.lower(),
        number,
        base,
        head,
    ):
        raise unverified("response_invalid")
    found, needed = _counted(answer)
    return {"wg_id": wg, "approval": approval, "valid": found, "required": needed}


def merge_freeze(account: Account, org: str, *, frozen: bool | None) -> dict[str, Any]:
    """The organization's merge freeze: shown, or set with `frozen` (ADR-1660 section 6); it holds no text."""
    if not is_uuid7(org):
        raise PlatformError("invalid_argument", reason="org")
    path = f"/v1/orgs/{segment(org)}/merge-freeze"
    if frozen is None:
        return {"org_id": org, "freeze": freeze_of(call(account, "GET", path))}
    return {"org_id": org, "freeze": freeze_of(call(account, "PUT", path, {"frozen": frozen}))}


# --- the commands ---


def _target(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return {"wg_id": args.wg, "target": merge_target(account, args.wg, args.pull)}


def _request(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_request(
        account, args.wg, args.pull, base=args.base, head=args.head, release=args.release, key=args.key
    )


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_list(account, args.wg)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_show(account, args.wg, args.request, follow=args.follow, timeout=args.timeout)


def _cancel(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_cancel(account, args.wg, args.request)


def _grants_cmd(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_grants(account, args.wg)


def _grant_set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_grant_set(
        account,
        args.wg,
        person=args.person,
        repo=args.repo,
        base=args.base,
        release=args.release,
        until=args.until,
    )


def _grant_revoke(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_grant_revoke(account, args.wg, args.grant)


def _freeze(account: Account, args: Any, context: Context) -> dict[str, Any]:
    frozen = True if args.on else False if args.off else None
    return merge_freeze(account, args.org, frozen=frozen)


def _approvals_cmd(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_approvals(account, args.wg, args.pull)


def _approve(account: Account, args: Any, context: Context) -> dict[str, Any]:
    signature = text_argument(args, context, "signature")
    return merge_approve(
        account, args.wg, args.pull, base=args.base, head=args.head, credential=args.credential, signature=signature
    )


HEAD_HELP = "the full head you confirm (as `merge target` shows it); the hub merges exactly this head or nothing"
RELEASE_HELP = "confirm a release base (staging, main)"


def register(tree: Tree) -> None:
    group = tree.group("merge", "merge requests to the hub, merge grants and the freeze (the hub alone merges)")
    sub = tree.command(
        group,
        "target",
        command(_target),
        "the pull request as the hub keeps it: base, head, state - what you confirm for a merge request",
        example="agent-platform merge target <owner>/<name>#<n> --wg <wg_id>",
        words="mergeziel ziel kopf basis merge target head base confirm bestätigen",
        then="agent-platform merge request <owner>/<name>#<n> --wg <wg_id> --base <base> --head <sha>",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "request",
        command(_request),
        "ask the hub to merge exactly one head of a pull request; a release base needs --release",
        writes=True,
        example="agent-platform merge request <owner>/<name>#<n> --wg <wg_id> --base develop --head <sha>",
        words="mergeanfrage anfragen mergen zusammenführen merge request ask hub",
        then="agent-platform merge show <request_id> --wg <wg_id> --follow",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub.add_argument("--base", required=True, help="the base you confirm (as `merge target` shows it)")
    sub.add_argument("--head", required=True, help=HEAD_HELP)
    sub.add_argument("--release", action="store_true", help=RELEASE_HELP)
    sub.add_argument("--key", help="the idempotency key of a repetition (8-64 of A-Z a-z 0-9 _ -); default: new")
    sub = tree.command(
        group,
        "list",
        command(_list),
        "the live merge requests of a workgroup and its newest ended ones, newest first",
        example="agent-platform merge list --wg <wg_id>",
        words="mergeanfragen liste merge requests list queue warteschlange",
        then="agent-platform merge show <request_id> --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "show",
        command(_show),
        "a merge request with its state, reason and decision history; --follow reads it again until it ended",
        example="agent-platform merge show <request_id> --wg <wg_id> --follow",
        words="mergeanfrage verlauf fortschritt grund merge request history progress reason follow",
        then="agent-platform merge cancel <request_id> --wg <wg_id>",
    )
    sub.add_argument("request")
    sub.add_argument("--wg", required=True)
    sub.add_argument("--follow", action="store_true", help="read again every few seconds until the request ended")
    sub.add_argument("--timeout", type=int, help=f"with --follow: seconds, 1-{FOLLOW_MAX} (default {FOLLOW_DEFAULT})")
    sub = tree.command(
        group,
        "cancel",
        command(_cancel),
        "cancel a merge request (its requester or an admin): a queued one at once, a running one before its write",
        writes=True,
        example="agent-platform merge cancel <request_id> --wg <wg_id>",
        words="zurückziehen abbrechen mergeanfrage withdraw cancel merge request",
        then="agent-platform merge list --wg <wg_id>",
    )
    sub.add_argument("request")
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "grants",
        command(_grants_cmd),
        "the merge grants of a workgroup: who may ask the hub to merge which repository into which base",
        example="agent-platform merge grants --wg <wg_id>",
        words="mergerechte berechtigung freigabe merge grants rights",
        then="agent-platform merge grant-set --wg <wg_id> --person <user_id> --repo <owner>/<name> --base develop",
    )
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "grant-set",
        command(_grant_set),
        "grant one person merge requests of one repository into one base (as the hub allows: an admin, never a"
        " session); a release base needs --release",
        writes=True,
        example="agent-platform merge grant-set --wg <wg_id> --person <user_id> --repo <owner>/<name> --base develop",
        words="mergerecht erteilen berechtigen merge grant set",
        then="agent-platform merge grants --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--person", required=True)
    sub.add_argument("--repo", required=True, help="owner/name")
    sub.add_argument("--base", required=True)
    sub.add_argument("--release", action="store_true", help=RELEASE_HELP)
    sub.add_argument("--until", help="the end (YYYY-MM-DDTHH:MM:SS.mmmZ)")
    sub = tree.command(
        group,
        "grant-revoke",
        command(_grant_revoke),
        "revoke a merge grant (never deleted); a queued request it covered is refused before its write",
        writes=True,
        example="agent-platform merge grant-revoke <grant_id> --wg <wg_id>",
        words="mergerecht entziehen widerrufen merge grant revoke",
        then="agent-platform merge grants --wg <wg_id>",
    )
    sub.add_argument("grant")
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "freeze",
        command(_freeze),
        "the organization's merge freeze: shown, or with --on/--off set (as the hub allows: an admin, never a session)",
        writes=True,
        example="agent-platform merge freeze --org <org_id>",
        words="mergestopp einfrieren notfall merge freeze emergency stop",
        then="agent-platform merge list --wg <wg_id>",
    )
    sub.add_argument("--org", required=True)
    switch = sub.add_mutually_exclusive_group()
    switch.add_argument("--on", action="store_true", help="freeze every merge of the organization at once")
    switch.add_argument("--off", action="store_true", help="thaw: queued requests go on")
    sub = tree.command(
        group,
        "approvals",
        command(_approvals_cmd),
        "the release approvals of the current head of a pull request: the text a passkey signs and how many count",
        example="agent-platform merge approvals <owner>/<name>#<n> --wg <wg_id>",
        words="freigabe freigaben release approvals passkey zwei schlüssel two keys",
        then="agent-platform merge approve <owner>/<name>#<n> --wg <wg_id> --base main --head <sha> --credential <id>"
        " --signature -",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "approve",
        command(_approve),
        "hand the hub one passkey approval of exactly one head into a release base (the armored signature a person's"
        " approval passkey made over the text of `merge approvals`); the hub verifies it",
        writes=True,
        example="agent-platform merge approve <owner>/<name>#<n> --wg <wg_id> --base main --head <sha>"
        " --credential <credential_id> --signature -",
        words="freigeben release approve passkey signatur signature",
        then="agent-platform merge approvals <owner>/<name>#<n> --wg <wg_id>",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub.add_argument("--base", required=True, help="the release base (staging, main) as `merge approvals` shows it")
    sub.add_argument("--head", required=True, help="the full head as `merge approvals` shows it")
    sub.add_argument("--credential", required=True, help="the credential ID (base64url) of the approval passkey")
    sub.add_argument("--signature", required=True, help="the armored signature, or - to read it from stdin")
