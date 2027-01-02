"""`github request METHOD PATH`: one request to GitHub's REST API through the person's own connected account, for the
person's agent with full access (ADR-5867).

The tool never calls GitHub and holds no token (rule E-62). It seals the request to the central executor as the device
request `github.request` and shows GitHub's answer, which comes back sealed to this agent alone. The hub and the
executor each check by themselves that the agent has full access; the tool decides nothing of it.

- **The answer** is GitHub's own: `status`, `headers` and the body. A JSON body is `body`, any other text `text`, and
  bytes that are no text `base64`; with `--output` the body goes into that file as it came. `truncated` says that the
  body was longer than the platform passes on. A refusal of GitHub is such an answer too, and the command then ends
  with `not_done`.
- **No blind repeat.** The executor sends a request at most once. When its answer was lost, the outcome is
  `act_unclear`; the command never sends the request again by itself.
- **Later.** `--wait 0` returns the request's ID at once, and `--request <id>` reads the answer of a request sent
  before.
- **An act with its own way** (`redirect`): a merge, Ready, an approval and a write onto a production branch. Nothing
  was sent; `redirect` names the act and what the request says about it, `next` the command that does it.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from agent_platform import devicereq, outfile, refusals
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import (
    GITHUB_REFUSED,
    GITHUB_REQUEST_BLOCKED,
    GITHUB_REQUEST_UNCLEAR,
    GITHUB_WAYS,
    PlatformError,
)
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7

KIND = devicereq.GITHUB_REQUEST_KIND
PURPOSE = "github_request"
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
STEP = "github request"
UNCLEAR = "act_unclear"
WAIT_S = 150
"""The wait by default: longer than the executor takes for its checks and the request together."""


def body_of(text: str) -> dict[str, Any]:
    """The JSON object of `--body`; `invalid_argument` for anything else."""
    try:
        found = parse_json(text.encode())
    except (CryptoError, UnicodeEncodeError):
        found = None
    if not isinstance(found, dict):
        raise PlatformError("invalid_argument", field="body")
    return found


def send(account: Account, asked: dict[str, Any]) -> dict[str, Any]:
    """The request sealed to the central executor the hub names; requests run side by side, each in its own slot."""
    device, keys, _can = devicereq.serving_device(account, None, PURPOSE, feature=KIND)
    return devicereq.submit(account, (device, keys), KIND, asked, slot=uuid7())


def joined(view: dict[str, Any], done: dict[str, Any]) -> bytes:
    """The body of GitHub's answer from its parts; `response_invalid` when one is missing or cannot be verified."""
    parts = {
        item["body"]["index"]: item["body"]["data"]
        for item in view["responses"]
        if item["status"] == "verified" and item["body"]["step"] == "part"
    }
    if sorted(parts) != list(range(done["parts"])):
        raise unverified("response_invalid")
    try:
        whole = b"".join(base64.b64decode(parts[index], validate=True) for index in range(done["parts"]))
    except ValueError:
        raise unverified("response_invalid") from None
    if len(whole) != done["bytes"]:
        raise unverified("response_invalid")
    return whole


def shown(raw: bytes, headers: dict[str, str], *, whole: bool) -> dict[str, Any]:
    """The body as the command names it (module docstring)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(raw).decode("ascii")}
    if whole and raw and "json" in headers.get("content-type", ""):
        try:
            return {"body": json.loads(text)}
        except (ValueError, RecursionError):
            pass
    return {"text": text}


def _refused(reason: str, outcome: str, step: str) -> None:
    refusals.not_done(STEP, PlatformError("hub_refused", reason=reason, outcome=outcome, next=step))


def result(view: dict[str, Any], found: dict[str, Any], output: str | None) -> dict[str, Any]:
    """What came of a request that ended; an act that did not come about is named in `refused`."""
    if found["step"] == "redirect":
        _refused("own_way", "redirect", GITHUB_WAYS[found["act"]])
        return {"redirect": {"act": found["act"], "parameters": found["parameters"]}}
    outcome = found["outcome"]
    if "status" not in found:
        step = GITHUB_REQUEST_UNCLEAR if outcome == UNCLEAR else GITHUB_REQUEST_BLOCKED
        _refused(found.get("reason", outcome), outcome, step)
        return {"outcome": outcome}
    raw = joined(view, found)
    if outcome != "done":
        _refused(outcome, outcome, GITHUB_REQUEST_UNCLEAR if outcome == UNCLEAR else GITHUB_REFUSED)
    answer = {name: found[name] for name in ("outcome", "status", "headers", "bytes", "truncated")}
    if output is None:
        return {**answer, **shown(raw, found["headers"], whole=not found["truncated"])}
    outfile.write(output, raw)
    return {**answer, "file": output}


def _asked(args: Any, context: Context) -> dict[str, Any]:
    method = args.method.upper()
    if method not in METHODS:
        raise PlatformError("invalid_argument", field="method")
    if not args.path.startswith("/"):
        raise PlatformError("invalid_argument", field="path")
    asked: dict[str, Any] = {"method": method, "path": args.path}
    if args.body is not None:
        asked["body"] = body_of(context.read_stdin() if args.body == "-" else args.body)
    if args.accept is not None:
        asked["accept"] = args.accept
    return asked


def _request(account: Account, args: Any, context: Context) -> dict[str, Any]:
    devicereq.check_wait(args.wait)
    if args.request is not None:
        if any(value is not None for value in (args.method, args.path, args.body, args.accept)):
            raise PlatformError("invalid_argument", field="request")
        prepared = devicereq.resume(account, args.request, (KIND,))
    elif args.method is None or args.path is None:
        raise PlatformError("invalid_argument", field="path")
    else:
        prepared = send(account, _asked(args, context))
    found = devicereq.wait(account, prepared, args.wait, frozenset({"done", "failed", "redirect"}))
    named = {"request_id": prepared["id"]}
    if found["step"] in ("waiting", "part"):
        return {**named, "waiting": True, "next": f"agent-platform github request --request {prepared['id']}"}
    if found["step"] == "failed":
        return devicereq.finish(prepared, found)
    return {**named, **result(devicereq.read(account, prepared), found, args.output)}


def register(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    sub = tree.command(
        group,
        "request",
        _request,
        "one request to GitHub's REST API as your person's own account (an agent with full access)",
        writes=True,
        example="agent-platform github request POST /repos/example-org/example-repo/actions/runs/7/cancel",
        words="api rest gh anfrage aufruf endpunkt endpoint call raw release tag cancel abbrechen kommentar loeschen",
        then="read `status` and `body`; a merge, Ready and an approval have their own command, which `redirect` names",
    )
    sub.add_argument("method", nargs="?", default=None, help="GET, HEAD, POST, PUT, PATCH or DELETE")
    sub.add_argument("path", nargs="?", default=None, help="the path at api.github.com with its query, from / on")
    sub.add_argument("--body", default=None, help="the JSON object to send, - for stdin")
    sub.add_argument("--accept", default=None, help="a media type of GitHub, e.g. application/vnd.github.raw+json")
    sub.add_argument("--output", default=None, help="write the body of the answer into this file")
    sub.add_argument("--request", default=None, help="read the answer of this earlier request instead of sending one")
    sub.add_argument("--wait", type=int, default=WAIT_S, help=f"seconds to wait for the answer (default {WAIT_S})")
