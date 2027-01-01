"""Executors `github.get_pull_request` and `github.create_pull_request` (05-runner.md section 12.1, 03-api.md
section 9).

`get_pull_request` answers brief unless `brief` is false or `body_offset` is given (`_brief`); a brief answer of a pull
request of a core repository comes from the hub's reader while it keeps it fresh (`hubpull.brief`, ADR-1417 amendment
of 2026-12-21: no request to GitHub, `hub_read_at` names its age), else it is read with one GraphQL query
(`pullquery.brief`, on the `graphql` budget), with the REST reads below as the fallback, and is the same either way.
The full answer: the pull request and its comments from the hub's mirror while the hub keeps them current, and its
files from the comparison of its two commits, which is asked once per head (`mirror`, ADR-2032 S9b); each part the hub
does not answer from GitHub: `GET /repos/{r}/pulls/{n}`, `GET /repos/{r}/pulls/{n}/files` and
`GET /repos/{r}/issues/{n}/comments` (both paginated). Patches are included
while their total stays within 1 MiB **and** the whole result within `RESULT_BUDGET` bytes of body JSON (the bound of
the session's answer; the `operation.result` event carries only the stored form without patches,
`operations.contentfree.result`, owner decision of 2026-12-12); every patch left out sets `truncated`.
Titles, bodies and comments are cut to the contract's lengths (also `truncated`); file and comment entries that do not
fit the contract are left out (`truncated`). Before patches are added the rest is fitted into the budget as well
(`fit`: the body down to one character, then the newest comments - the last one cut instead of left out -, then the
last files, then the title). The budget is what a session reads in one answer (`RESULT_BUDGET`), so a long body is
not lost but continued: the answer starts the body at `body_offset` and names `body_next_offset` for the next one
(`window`, `follow`); an answer with `body_offset` above 0 continues the body only, without files, comments or patches.

`mergeable` and `mergeable_state` (KOR-48, ADR-084 section 2) are passed on as GitHub answers them (`mergeability`;
`mergeable` true, false or null, `mergeable_state` GitHub's word, e.g. `clean`, `dirty`, `draft`, `unknown`). GitHub
computes `mergeable` asynchronously and starts on the first read. Every answer of `get_pull_request` asks GitHub for
the pull request once (ADR-2032): the REST read (`read_pull` with `settled` False) and the brief query
(`pullquery.brief`) are not repeated while `mergeable` is null, and null is passed on as unknown (a client shows it as
"being checked", never as "no conflict"; a session reads it again with a later operation).

`create_pull_request`: `GET /repos/{r}/pulls?head=<owner>:<head>&base=<base>&state=open` first: an open pull request for
the same head and base ends the operation with it and `existing:true` (the pipeline answers MCP `duplicate`); otherwise
`POST /repos/{r}/pulls {title, head, base, body?, draft}` (`draft` defaulted from the workgroup settings by the formal
checks). A `422` because such a pull request was opened meanwhile is answered the same way; an unknown head or base is
`not_found`; other refusals are `upstream_error`. An identity that may only read the repository opens the pull request
from its fork when the fork holds `head` (the pre-check's `fork`, HOT-33): `head` is then `<fork owner>:<head>` and the
result names the fork (`fork`) and what will not run for it (`fork_notice`, `fork.notice`).

The page line (PR-2279): when the hub answered the registration with the address of the pull request's page without
its number (`pull_page`, kept with the checks), the creation writes the text a second time, with the address first, as
part of the same operation (`page_line`, `PATCH /repos/{r}/pulls/{n} {body}`, nothing when it is first already); so
does a creation of this session found again after a lost answer, but never a pull request somebody else opened. It
reads nothing: it decides from the text of this operation alone, and the answer of the second write is the creation's
result (ADR-2032 pull request B: no read after a write whose answer names the result). The
pull request exists whatever that write does: a refusal is logged (`runner.github page_line ... outcome=`) and the
result stands; the hub's job `pulls.page_link` (#2319) puts a missing line first. Without the hub's
answer the creation is the one write it was before.

`existing` names only a pull request this session did not open (D-12, CI-02: the runner seals its link as adopted). An
open pull request found for the same head and base counts as the session's own creation only when GitHub names the
identity's own account as its author (`user.id` = the client's `account`) and GitHub's `created_at` lies inside the span
of an operation of this session for the same repository, head and base that may have sent the `POST` without getting
its answer, each end widened by `OWN_SKEW_S`:

- this operation, once it may have sent its `POST` (a later attempt after a lost answer; the `422` of a pull request
  that exists answers the attempt's own `POST`, which created nothing, so on the first attempt it counts as no
  creation): from its `created_at` to now;
- an earlier operation that ended without a pull-request number (failed, expired, or failed as `timeout` after a
  restart): from its `created_at` to its `updated_at` (when it ended).

A pull request of the same account opened outside every such span (hours after a failed operation, or before the
session asked) is somebody else's and stays `existing`. So is one that another session of this device may have opened
(follow-up of #4598; `_other_span`): the same account does not tell two sessions apart, so an operation of another
session for the same repository, head and base that runs, or that ran and whose span holds GitHub's `created_at`, makes
it `existing`, unless that operation's result excludes it (it found a pull request open already, or names another
number or another ID). An operation that never ran, such as one the hub answered as a duplicate, opened nothing and does
not count. CI counts only a result without `existing` (`ci/area.py`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import body_json
from agent_runner.github import app, fork, hubpull, merge, mirror, ops, pull_page, pullbatch, pullquery
from agent_runner.github.client import GitHubClient, GitHubError, ReadyRefused, TextRefused
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.rules import branch_valid
from agent_runner.orgs.db import session

PATCH_LIMIT = 1024 * 1024
RESULT_BUDGET = 48 * 1024
"""Bytes of body JSON of a full answer of `github.get_pull_request` and of `github.get_issue`: what a session reads in
one tool answer. Its agent takes a tool answer of at most about 25,000 tokens into the conversation and puts a longer
one into a file outside the session's workspace, which the session may not read; on 2026-12-18 a session that needed a
pull request's text therefore read it unauthenticated from its work VM and waited half an hour for GitHub's limit of
an address (task 01a27edc). 48 KiB stays below that bound also for text of about two characters per token; a long body
continues with `body_offset` (`window`, `follow`), so nothing a session needs is out of its reach."""
MAX_TITLE = 1024
MAX_TEXT = 262144
MAX_FILES = 3000
MAX_COMMENTS = 10000
FILE_STATUSES = frozenset({"added", "removed", "modified", "renamed", "copied", "changed", "unchanged"})
PATH_RE = re.compile(r"^[^/\x00-\x1f\x7f][^\x00-\x1f\x7f]{0,4095}$")
EXISTS_TEXT = "a pull request already exists"
REREAD_DELAYS = (1.0, 2.0)
"""Seconds before the second and the third read of an open pull request whose `mergeable` is still null, for a caller
that reads `read_pull` with `settled` (the conflict watch); `get_pull_request` reads once (module docstring)."""
MERGEABLE_STATE_RE = re.compile(r"^[a-z_]{1,32}$")
OWN_SKEW_S = 30.0
"""How far GitHub's `created_at` of the session's own pull request may lie outside the span of the operation that sent
its `POST` (module docstring): the clocks of GitHub and of this device differ, and GitHub keeps whole seconds. Not
`sync.hints.MAX_SKEW_S` (5 s): that is the skew at which the runner logs `clock_skew` against the hub and goes on
working, so a working device may well be further off; a bound too tight here turns a creation into an adoption."""


def ref_of(value: object) -> dict[str, str]:
    data = ops.obj(value)
    ref = data.get("ref")
    if not branch_valid(ref):
        raise ops.invalid()
    return {"ref": str(ref), "sha": ops.text(data.get("sha"), ops.SHA_RE)}


def head_repo(pull: Mapping[str, Any]) -> dict[str, int]:
    """`{head_repo_id}`, GitHub's immutable ID of the repository of the pull request's head, where the answer names it
    (`head.repo.id`: GitHub's REST answer, the brief GraphQL query `pullquery` and the background rounds' `pullbatch`
    do; the hub's brief state `hubpull` and its mirror `mirror.pull` do not), else `{}`. Only this device's plain
    `result` column keeps it (`records.DEVICE_ONLY`): with the other rows of its pull request it tells the repository
    of the head where the write names an ID too (`contexts.store.pull_of_branch`); a pull request known by no ID and no
    name of its head (a read without it alone) counts only while no candidate fits by an ID or a name."""
    head = pull.get("head")
    named = ops.repo_id(head.get("repo")) if isinstance(head, dict) else None
    return {} if named is None else {"head_repo_id": named}


def cut(value: str, limit: int) -> tuple[str, bool]:
    return (value[:limit], True) if len(value) > limit else (value, False)


def _file(item: object) -> tuple[dict[str, Any], str | None] | None:
    try:
        data = ops.obj(item)
        path = ops.text(data.get("filename"), PATH_RE)
        additions, deletions = data.get("additions"), data.get("deletions")
        counts_ok = all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (additions, deletions))
    except GitHubError:
        return None
    status = data.get("status")
    if status not in FILE_STATUSES or not counts_ok:
        return None
    patch = data.get("patch")
    entry = {"path": path, "status": status, "additions": additions, "deletions": deletions}
    return entry, patch if isinstance(patch, str) else None


def comment_entry(item: object) -> tuple[dict[str, Any], bool] | None:
    try:
        data = ops.obj(item)
        entry = {
            "id": ops.integer(data.get("id")),
            "author": ops.text(ops.obj(data.get("user")).get("login"), ops.LOGIN_RE),
            "created_at": ops.text(data.get("created_at"), ops.TIME_RE),
        }
    except GitHubError:
        return None
    text = data.get("body")
    body, shortened = cut(text if isinstance(text, str) else "", MAX_TEXT)
    return {**entry, "body": body}, shortened


def _header(pull: dict[str, Any]) -> tuple[dict[str, Any], bool, bool]:
    """The fields every answer has, whether the title was cut and whether the body was cut."""
    title, cut_title = cut(ops.text(pull.get("title"), re.compile(r"^.*$", re.S)), MAX_TITLE)
    text = pull.get("body")
    body: str | None = None
    cut_body = False
    if isinstance(text, str):
        body, cut_body = cut(text, MAX_TEXT)
    state = pull.get("state")
    if state not in ("open", "closed"):
        raise ops.invalid()
    found = {
        "number": ops.integer(pull.get("number"), ops.MAX_NUMBER),
        "title": title,
        "body": body,
        "state": state,
        "draft": ops.flag(pull.get("draft")),
        "head": ref_of(pull.get("head")),
        "base": ref_of(pull.get("base")),
        "url": ops.text(pull.get("html_url"), ops.URL_RE),
    }
    return found, cut_title, cut_body


async def read_pull(
    client: GitHubClient, repo: str, number: int, *, settled: bool = True, text: bool = False
) -> dict[str, Any]:
    """`GET /repos/{repo}/pulls/{number}`, read again while the pull request is open and `mergeable` is null
    (`REREAD_DELAYS`); the last answer. In a background round the answer of the round's GraphQL query when it has one
    (`pullbatch.pull`, ADR-809 section 3). `settled` False: one read, `mergeable` neither read again nor waited for -
    the caller does not use it, or passes a null on as unknown (`get_pull_request`, module docstring). `text`: the
    caller judges the title and text, so the round's answer is taken only as `pullbatch.pull` gives it for that."""
    batched = await pullbatch.pull(client, repo, number, settled=settled, delays=REREAD_DELAYS, text=text)
    if batched is not None:
        return batched
    path = f"/repos/{repo}/pulls/{number}"
    pull = ops.obj((await client.request("GET", path)).data)
    for delay in REREAD_DELAYS if settled else ():
        if pull.get("state") != "open" or pull.get("mergeable") is not None:
            break
        await client.sleep(delay)
        pull = ops.obj((await client.request("GET", path)).data)
    return pull


async def read_counted(client: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    """The pull request for a judgement of its title and text that needs the count of its changed files, which the
    round's query had not named yet (`changed_files` None, `pullbatch.pull` with `text`): from the round's query, asked
    again after `REREAD_DELAYS` while GitHub has not settled the merge state, else one `GET /pulls/{n}`."""
    batched = await pullbatch.pull(client, repo, number, delays=REREAD_DELAYS, text=True)
    if batched is not None and batched["changed_files"] is not None:
        return batched
    return ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)


def mergeability(pull: dict[str, Any]) -> dict[str, Any]:
    """`{mergeable, mergeable_state}` of GitHub's answer (a missing state is `unknown`); another form is invalid."""
    value = pull.get("mergeable")
    if value is not None and not isinstance(value, bool):
        raise ops.invalid()
    return {"mergeable": value, "mergeable_state": ops.text(pull.get("mergeable_state", "unknown"), MERGEABLE_STATE_RE)}


def review2_of(repo: str, result: dict[str, Any], task: str | None = None) -> dict[str, str | None]:
    """`review2_model` of the answer (ADR-1882), only for the centrally governed Review 2 scope
    (`review_rule.governed_model`): the model Review 2 of this pull request must run with now - for a session of `task`
    the base's model where the hub named the task as one that cannot start the preferred one (second amendment of
    2026-12-23) -, so a session starts its Review 2 subagent with it and the profile `review` before the review runs;
    null while the rule applies but the hub's decision is not known on this device yet (wait: the merge's review rule
    refuses `review_unreadable` then); absent where no central Review 2 model rule applies, so a review there goes on
    exactly as before."""
    from agent_runner.github import review_rule  # noqa: PLC0415 - the review rule imports the guard's modules

    model = review_rule.governed_model(repo, str(result["base"]["ref"]), task)
    if model is None:
        return {}
    return {"review2_model": None if model == review_rule.GOVERNED_UNKNOWN else model}


def _task_of(ctx: OperationContext) -> str | None:
    """The task of the operation's session, whose Review 2 model the hub may have decided apart from its base's
    (`review2_of`); None where the session names none."""
    task = getattr(ctx.session, "task_id", None)
    return None if task is None else str(task)


async def _brief_read(ctx: OperationContext, client: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    """The brief answer (module docstring): the hub's state of a core pull request without a request to GitHub, else
    one GraphQL query, REST the fallback; either asks GitHub for the pull request once."""
    kept = await hubpull.brief(ctx, repo, number)
    task = _task_of(ctx)
    if kept is not None:
        client.saw_commit(repo, kept["head"]["sha"])  # the head a review reads next (`objects.commit_sha`)
        return {**kept, **review2_of(repo, kept, task)}
    queried = await pullquery.brief(client, repo, number)
    pull, state = queried if queried is not None else (await read_pull(client, repo, number, settled=False), None)
    result, cut_title, _cut_body = _header(pull)
    client.saw_commit(repo, result["head"]["sha"])
    result.update(mergeability(pull))
    result.update(review2_of(repo, result, task))
    return {**await _brief(client, repo, result, cut_title, state), **head_repo(pull)}


async def _changed_files(client: GitHubClient, repo: str, number: int, kept: dict[str, Any] | None) -> list[Any]:
    """The changed files of the pull request: of `kept`, the hub's, from the comparison of its commits (`mirror.files`),
    else its own list at GitHub."""
    found = None if kept is None else await mirror.files(client, repo, kept)
    return await client.items(f"/repos/{repo}/pulls/{number}/files") if found is None else found


async def _written_comments(
    ctx: OperationContext, client: GitHubClient, repo: str, number: int, kept: dict[str, Any] | None
) -> list[Any]:
    """The comments of the pull request: the hub's when it answered the pull request (`kept`), else GitHub's list."""
    found = None if kept is None else await mirror.comments(mirror.Asker(ctx, client), repo, number)
    return await client.items(f"/repos/{repo}/issues/{number}/comments") if found is None else found


async def get_pull_request(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    repo, number = str(ctx.params["repo"]), int(ctx.params["number"])
    if app.brief_read(ctx.params):
        return await _brief_read(ctx, client, repo, number)
    offset = int(ctx.params.get("body_offset", 0))
    # one read of the pull request, no wait for `mergeable` (module docstring); a continuation reads no files,
    # comments or patches
    kept = await mirror.pull(mirror.Asker(ctx, client), repo, number)
    pull = await read_pull(client, repo, number, settled=False) if kept is None else kept
    result, cut_title, cut_body = _header(pull)
    client.saw_commit(repo, result["head"]["sha"])
    result.update(mergeability(pull))
    result.update(review2_of(repo, result, _task_of(ctx)))
    truncated = cut_title or cut_body
    text = result["body"]
    # `body_next_offset` holds its widest value while `fit` measures (`follow` sets it)
    result.update(body=window(text, offset), body_offset=offset, body_next_offset=MAX_TEXT)
    if offset > 0:
        result.update(files=[], comments=[], truncated=truncated)
        fit(result, ("body", "title"), continued="body")
        return {**follow(result, text), **head_repo(pull)}
    files: list[tuple[dict[str, Any], str | None]] = []
    for item in await _changed_files(client, repo, number, kept):
        found = _file(item)
        if found is None or len(files) >= MAX_FILES:
            truncated = True
            continue
        files.append(found)
    comments: list[dict[str, Any]] = []
    for item in await _written_comments(ctx, client, repo, number, kept):
        made = comment_entry(item)
        if made is None or len(comments) >= MAX_COMMENTS:
            truncated = True
            continue
        comments.append(made[0])
        truncated = truncated or made[1]
    result["files"] = [entry for entry, _patch in files]
    result["comments"] = comments
    result["truncated"] = truncated
    if await readable(ctx):
        fit(result, PULL_KEYS, continued="body")
    else:
        fit(result, OLDER_PULL_KEYS)
    used = len(body_json(follow(result, text)))
    total = 0
    for entry, patch in files[: len(result["files"])]:
        if patch is None:
            continue
        size = len(body_json(patch)) + len(',"patch":')
        if total + len(patch.encode("utf-8")) > PATCH_LIMIT or used + size > RESULT_BUDGET:
            result["truncated"] = True
            continue
        entry["patch"] = patch
        total += len(patch.encode("utf-8"))
        used += size
    return {**result, **head_repo(pull)}  # after `fit`: the device-only key never counts against the answer's size


PULL_KEYS = ("body", "comments", "files", "title")
"""The order `fit` cuts a full answer of `github.get_pull_request` in: the body first, as it is continued."""
OLDER_PULL_KEYS = ("comments", "body", "files", "title")
"""The former order, for a guest without `guest_features.READABLE`: it cannot continue the body, so comments give way
first and the body keeps the most of it that fits the answer (at least one character, `truncated`)."""


def fit(
    result: dict[str, Any],
    keys: tuple[str, ...] = PULL_KEYS,
    continued: str | None = None,
    comment_continued: bool = False,
) -> int:
    """Shrink a result without patches to `RESULT_BUDGET` bytes of body JSON in the order of `keys` - by default the
    body first, then the newest comments, then the last files, then the title (`github.get_issue` passes its own
    `keys`) - and return its size. Each cut is exact and done once per key: a text keeps its longest prefix that fits
    (`_prefix`), a list its longest head that fits (`_head`), both found by binary search on the bytes of JSON, so a
    large answer costs a few measurements per key, not one per entry. Every cut sets `truncated`, except the cut of
    the text `continued` (the body of a full answer, which `follow` continues) and, with `comment_continued`, of the
    comment of a page of one (which `comment_next_offset` continues). The body keeps at least one character in every
    order, so `body_next_offset` always names a later character; of `comments` the last one is never left out but cut,
    to at least one character."""
    used = len(body_json(result))
    for key in keys:
        value = result[key]
        if used <= RESULT_BUDGET:
            break
        if isinstance(value, list):
            minimum = 1 if key == "comments" else 0
            if len(value) > minimum:
                del value[_head(result, key, minimum) :]  # `_head` keeps fewer than all: the whole list is too large
                result["truncated"] = True
                used = len(body_json(result))
            if key == "comments" and value and used > RESULT_BUDGET and len(value[0]["body"]) > 1:
                value[0] = {**value[0], "body": _prefix(value[0]["body"], used - RESULT_BUDGET, 1)}
                if not comment_continued:
                    result["truncated"] = True
                used = len(body_json(result))
        elif isinstance(value, str):
            floor = 1 if key == "body" else 0
            if len(value) > floor:
                result[key] = _prefix(value, used - RESULT_BUDGET, floor)
                if key != continued:
                    result["truncated"] = True
                used = len(body_json(result))
    return used


def _head(result: dict[str, Any], key: str, minimum: int) -> int:
    """The most leading entries of the list `result[key]`, at least `minimum`, with which `result` stays within
    `RESULT_BUDGET` bytes of JSON (a binary search; `result[key]` is the same list afterwards)."""
    value = result[key]
    low, high = minimum, len(value) - 1
    try:
        while low < high:
            middle = (low + high + 1) // 2
            result[key] = value[:middle]
            if len(body_json(result)) <= RESULT_BUDGET:
                low = middle
            else:
                high = middle - 1
    finally:
        result[key] = value
    return low


def _prefix(text: str, excess: int, floor: int) -> str:
    """The longest prefix of `text`, at least `floor` characters, whose JSON is at least `excess` bytes shorter than
    the JSON of `text` (a binary search: a character takes one to six bytes of JSON)."""
    allowed = len(body_json(text)) - excess
    low, high = min(floor, len(text)), len(text) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if len(body_json(text[:middle])) <= allowed:
            low = middle
        else:
            high = middle - 1
    return text[: max(low, min(floor, len(text)))]


async def readable(ctx: OperationContext) -> bool:
    """The guest of the operation's VM knows the continued body (`guest_features.READABLE`); without a store (a direct
    call of the executor) or without a VM yet it counts as current, as `current_guest` does."""
    from agent_runner.subagents import guest_features  # noqa: PLC0415 - the gates import the operations

    db = getattr(ctx.env, "db", None)
    if db is None:
        return True
    return await guest_features.current_guest(db, getattr(ctx.operation, "vm_id", None), guest_features.READABLE)


def window(text: str | None, offset: int) -> str | None:
    """The body from the character `offset` on (empty beyond its end); `fit` then cuts it to the budget."""
    return None if text is None else text[offset:]


def follow(result: dict[str, Any], text: str | None) -> dict[str, Any]:
    """Name in `result` where its body continues: `body_next_offset`, the character after the part the answer holds,
    or null when the answer reaches the end of `text` (or there is no body). It names only a character after
    `body_offset`: `fit` keeps at least one character of a body that goes on."""
    part = result["body"]
    start = result["body_offset"]
    end = start + len(part) if isinstance(part, str) else 0
    result["body_next_offset"] = end if text is not None and start < end < len(text) else None
    return result


def _created(data: object, existing: bool) -> dict[str, Any]:
    pull = ops.obj(data)
    found: dict[str, Any] = {
        "number": ops.integer(pull.get("number"), ops.MAX_NUMBER),
        "url": ops.text(pull.get("html_url"), ops.URL_RE),
        "id": ops.integer(pull.get("id")),
        "draft": ops.flag(pull.get("draft")),
    }
    if existing:
        found["existing"] = True
    return {**found, **head_repo(pull)}


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


async def _earlier_span(ctx: OperationContext, created: datetime) -> bool:
    """An earlier operation of the session for the same repository, head and base ended without a pull-request number
    and its span (`created_at` to `updated_at`, each end widened by `OWN_SKEW_S`) holds `created` (module
    docstring)."""
    session_id = getattr(ctx.operation, "session_id", None)
    if session_id is None:
        return False
    params, skew = ctx.params, timedelta(seconds=OWN_SKEW_S)
    async with session(ctx.context.pool) as conn:
        cursor = await conn.execute(
            "SELECT 1 FROM runner.operation WHERE session_id = %s AND id <> %s AND type = 'github.create_pull_request'"
            " AND state NOT IN ('received', 'accepted', 'executing')"
            " AND (result IS NULL OR jsonb_typeof(result->'number') IS DISTINCT FROM 'number')"
            " AND jsonb_typeof(params->'repo') = 'string' AND lower(params->>'repo') = lower(%s)"
            " AND params->>'head' = %s AND params->>'base' = %s AND created_at <= %s AND updated_at >= %s LIMIT 1",
            (
                session_id,
                str(ctx.operation.id),
                str(params["repo"]),
                str(params["head"]),
                str(params["base"]),
                created + skew,
                created - skew,
            ),
        )
        return await cursor.fetchone() is not None


async def _other_span(ctx: OperationContext, pull: Mapping[str, Any], created: datetime) -> bool:
    """An operation of another session of this device for the same repository, head and base may have opened `pull`
    (module docstring): it runs, or it succeeded or failed and its span (`created_at` to `updated_at`, each end widened
    by `OWN_SKEW_S`) holds `created`, and it did not end with a result that excludes it - one that found a pull request
    open already (`existing`) or opened another one (another number, or another ID where both name one). Every other
    state is one of an operation whose executor never ran (`pipeline`: `executing` is stored before it and never goes
    back), which sent no `POST`: received, accepted, expired, or answered as duplicate, denied or rejected."""
    session_id = getattr(ctx.operation, "session_id", None)
    if session_id is None:
        return False
    params, skew = ctx.params, timedelta(seconds=OWN_SKEW_S)
    number, ident = pull.get("number"), pull.get("id")
    async with session(ctx.context.pool) as conn:
        # a term that cannot be judged (no number or ID on one side) excludes nothing: COALESCE(..., false)
        cursor = await conn.execute(
            "SELECT 1 FROM runner.operation WHERE session_id IS DISTINCT FROM %(session)s AND id <> %(op)s"
            " AND type = 'github.create_pull_request'"
            " AND jsonb_typeof(params->'repo') = 'string' AND lower(params->>'repo') = lower(%(repo)s)"
            " AND params->>'head' = %(head)s AND params->>'base' = %(base)s AND created_at <= %(late)s"
            " AND (state = 'executing' OR (state IN ('succeeded', 'failed') AND updated_at >= %(early)s))"
            " AND NOT COALESCE(result->'existing' = 'true'::jsonb"
            " OR (jsonb_typeof(result->'number') = 'number' AND result->'number' <> to_jsonb(%(number)s::bigint))"
            " OR (jsonb_typeof(result->'id') = 'number' AND result->'id' <> to_jsonb(%(ident)s::bigint)), false)"
            " LIMIT 1",
            {
                "session": session_id,
                "op": str(ctx.operation.id),
                "repo": str(params["repo"]),
                "head": str(params["head"]),
                "base": str(params["base"]),
                "late": created + skew,
                "early": created - skew,
                "number": number if type(number) is int else None,
                "ident": ident if type(ident) is int and 0 < ident < 2**63 else None,
            },
        )
        return await cursor.fetchone() is not None


async def _own(ctx: OperationContext, client: GitHubClient, pull: dict[str, Any], *, posted: bool) -> bool:
    """The session opened `pull` itself (module docstring); `posted`: this operation may have sent its `POST`. Never
    while another session of the same account may have opened it (`_other_span`): the same account does not tell two
    sessions apart."""
    user, created = pull.get("user"), _time(pull.get("created_at"))
    author = user.get("id") if isinstance(user, dict) else None
    if client.account is None or author != client.account or created is None:
        return False
    started = getattr(ctx.operation, "created_at", None)
    skew = timedelta(seconds=OWN_SKEW_S)
    if posted and isinstance(started, datetime) and started - skew <= created <= datetime.now(UTC) + skew:
        mine = True
    else:
        mine = await _earlier_span(ctx, created)
    return mine and not await _other_span(ctx, pull, created)


async def _open_pull(
    ctx: OperationContext, client: GitHubClient, repo: str, head: str, base: str, *, posted: bool
) -> dict[str, Any] | None:
    """The open pull request of `head` (a branch of `repo`, or `<owner>:<branch>` of a fork) into `base`, `existing`
    unless the session opened it itself (`posted`: this operation may have sent its `POST`). The session's own creation
    found again (an earlier attempt's answer was lost) gets the page line its creation would have written (`page_line`,
    PR-2279, from the text GitHub's list names); a pull request somebody else opened is left as it is - the hub's job
    `pulls.page_link` (#2319) writes its line."""
    label = head if ":" in head else f"{repo.split('/', 1)[0]}:{head}"
    params = {"head": label, "base": base, "state": "open"}
    answer = await client.request("GET", f"/repos/{repo}/pulls", params=params)
    if not isinstance(answer.data, list):
        raise ops.invalid()
    if not answer.data:
        return None
    pull = ops.obj(answer.data[0])
    found = _created(pull, not await _own(ctx, client, pull, posted=posted))
    if "existing" not in found:
        patched = await page_line(ctx, client, repo, found["number"], pull.get("body"))
        if patched is not None:
            found = _created(patched, False)  # the second write's own answer is the result, as for a creation
    return found


async def create_pull_request(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    repo, head, base = str(params["repo"]), str(params["head"]), str(params["base"])
    routed = ctx.data.get("fork")
    forked: dict[str, str] = {}
    if isinstance(routed, dict):  # the head is a branch of the identity's fork (HOT-33)
        head, forked = str(routed["head"]), fork.notice(repo, ops.text(routed["repo"], ops.REPO_RE))
    existing = await _open_pull(ctx, client, repo, head, base, posted=ctx.attempt > 1)  # a lost answer of attempt 1
    if existing is not None:
        return {**existing, **forked}
    body: dict[str, object] = {"title": params["title"], "head": head, "base": base, "draft": bool(params["draft"])}
    if "body" in params:
        body["body"] = params["body"]
    try:
        answer = await client.request("POST", f"/repos/{repo}/pulls", body=body)
    except GitHubError as error:
        if error.kind != "unprocessable" or isinstance(error, TextRefused | ReadyRefused):
            # a refused text (ADR-657) reaches the session as `params_invalid`, a create the Ready rule refused
            # before it was sent (ADR-1298) as `rights_denied` with `ready_rule=ready_not_permitted` and its log
            # line (`ops.executor`)
            raise
        if EXISTS_TEXT in error.message.lower():
            # the `422` answers this attempt's own `POST`, which created nothing: only a lost answer of an earlier
            # attempt may have opened it (module docstring)
            found = await _open_pull(ctx, client, repo, head, base, posted=ctx.attempt > 1)
            if found is not None:
                return {**found, **forked}
        if "field:head" in error.message or "field:base" in error.message:
            raise OperationFailed("not_found", message="The head or base branch does not exist.") from None
        raise OperationFailed("upstream_error", message="GitHub refused to open the pull request.") from None
    created = _created(answer.data, False)
    patched = await page_line(ctx, client, repo, created["number"], params.get("body"))
    if patched is not None:
        created = _created(patched, False)  # the second write's own answer is the result: no read after it
    return {**created, **forked}


async def page_line(
    ctx: OperationContext, client: GitHubClient, repo: str, number: int, body: object
) -> dict[str, Any] | None:
    """The second write of a creation (PR-2279, `pull_page`): with the hub's page address kept with the checks, the
    text with that line first (`pull_page.put_first`), `PATCH /repos/{r}/pulls/{n} {body}`, unless its first line is
    the line already; without the hub's answer nothing. The pull request exists whatever this write does: a refusal or
    a failure is logged with GitHub's kind (`runner.github page_line ... outcome=refused:<kind>`) and the creation's
    result stands - the hub's job `pulls.page_link` (#2319) puts a missing line first. It decides only
    from the text of this operation (the session's, or GitHub's own answer the creation found), reads nothing at GitHub
    and answers GitHub's answer to its write (an object), which the creation returns as its result; None when it wrote
    nothing or GitHub refused it."""
    prefix = pull_page.kept(getattr(ctx.operation, "checked", None))
    if prefix is None:
        return None
    line = pull_page.address(prefix, number)
    text = body if isinstance(body, str) else ""
    patched: dict[str, Any] | None = None
    if pull_page.first(text, line):
        outcome = "present"
    else:
        written = {"body": pull_page.put_first(text, line)}
        try:
            answer = await client.request("PATCH", f"/repos/{repo}/pulls/{number}", body=written)
        except GitHubError as error:
            outcome = f"refused:{error.kind}"
        else:
            outcome = "written"
            patched = answer.data if isinstance(answer.data, dict) else None
    ctx.context.log.write(f"runner.github page_line operation_id={ctx.operation.id} pr={number} outcome={outcome}\n")
    return patched


async def _brief(
    client: GitHubClient, repo: str, result: dict[str, Any], cut_title: bool, state: str | None = None
) -> dict[str, Any]:
    """`brief` true, or absent without `body_offset` (`app.brief_read`; HOT-52, the default since 2026-12-09): the
    header without body, files and comments, and the state of the head's checks - `state` when the query of
    `pullquery.brief` named it, else read with REST (a request per hundred check runs and one for the statuses, as
    `github.get_checks`) - small enough to read for any pull request. `truncated` names only a cut title (there is no
    body). When GitHub refuses the reads of the checks for good (no access to checks, an answer that cannot be read)
    the answer goes without `checks` - their state is unknown - instead of losing the head and
    `mergeable` the agent asked for; a rate limit or a failure a retry may mend fails the read as any other, so the
    operation waits for GitHub, and so does a refused token or an SSO requirement, whose answer names the person's
    next step."""
    result.update(body=None, files=[], comments=[], truncated=cut_title, brief=True)
    if state is not None:
        result["checks"] = {"state": state}
        return result
    try:
        found = await merge.checks_of(client, repo, str(result["head"]["sha"]))
    except GitHubError as error:
        if error.retryable or error.kind in ("rate_limited", "unauthorized") or error.sso:
            raise
        return result
    result["checks"] = {"state": found["state"]}
    return result


execute_get = ops.executor(get_pull_request)
execute_create = ops.executor(create_pull_request)
