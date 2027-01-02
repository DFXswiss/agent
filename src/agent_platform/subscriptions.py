"""Subscriptions logged in centrally (KOR-69, ADR-090; 03-api.md section 4.8, 11-agent-access.md section 8.4;
rules E-30, E-31, E-04).

Every subscription is a record of the user or of an organization, `claude_subscription` of the first provider or
`openai_subscription` of the second one (`--program`), and every command takes either by its ID (PR-3381,
`agent_platform.sublist` reads the one list of both) with the same options and the same steps (the owner's order of
2026-12-27); only the page at the provider differs. The primary record serves the user's own sessions and keeps the
form the web client knows (it is written by `claude login` and `claude connect`, the second provider's by `program
login`); further
subscriptions are created by a login on a platform device and serve nothing until their use is switched on (default:
measure only). The token is created on the device and never printed here.

- `subscriptions list`: `GET /v1/me/subscriptions?list=one` (metadata and the newest reading), then every record (`GET
  /v1/subscriptions/{id}`), checked like every own record (owner, ID and kind of the header, author the user, the
  user's agent or a device the verified logs entitle to the user's `CK`, signature, the user's `CK` of the record's
  epoch, a body of its kind's contract under `contracts/credentials/`). `providers`: how many of the listed
  `subscriptions` each provider has (`provider_counts`), and the same per group of `shared`; `summary_counts` says what
  the counts of `summary` are instead. Per subscription: `provider` (`claude` or `openai`, as the hub names it), `name`
  (the primary one is `own sessions`), `note`, the `email` it signed in with, `status` (`logged_in`, `not_logged_in`:
  no token; `relogin`: the measuring device could not renew it, KOR-71; never "not readable" (SUB-NEED): with the
  hub's `need` `login_needed`, `check_needed` (a check for humans) or `renewing` (the platform logs it in itself), with
  `need` `{cause, blocker}` and `since` - also a subscription the provider refuses (a `blocked` limit: `login_needed`
  since the block, cause `provider_refused`, blocker `manual`, unless its device stored a need) and a record from before
  whose account nobody names while the hub still lists it (`login_needed` without a `need` of its own, its `title` the
  record ID; the login stores the address, ADR-1892 section 6e); a refused token without a need (an older hub) is
  `login_needed` since the refusal; `unverifiable` with its code), `use`, `login` (the kind: `oauth_login`,
  `setup_token`, `login_token`), `expires_at` of the access token, `plan` (`type`: `unknown` when the login
  names none; `tier`), for the primary record its own sealed name as `record_name` when it has one (`name` stays
  `own sessions`), the last reading (`week_percent`, `week_resets_at`, `window_percent`, `window_resets_at`,
  `measured_at`, `device_id`; one whose measurement failed: `measured_at` null and `failure` `{cause, at, text}` - the
  hub lists a subscription only with a reading or its failure, ADR-1892 section 6d) and, for a
  subscription that is not logged in or needs a login or a check, `next` with the command that logs it in.
  `summary`: the line of every category of the page "My subscriptions" as the hub computes it (number of
  subscriptions, per provider when there are several, "usable now: x of y", "net x% free", the next release;
  `agent_platform.subsummary`) - every figure of "how much is left" is in
  `subscriptions summary`, never computed from the readings here. From a hub that names the
  subscriptions asking their owner (`owner_requests`) `summary` ends with the line of the figure "Action needed" of
  `subscriptions summary`. When a hub before the one list could not say in its figures what the own login of the second
  provider needs (its status `unchecked`), `summary` is null and `summary_code` says why: the list comes back without
  asking for the same figures again.
  An own subscription whose account is already a subscription of one of the user's organizations (the hub's
  `duplicate`, HOT-39, ADR-081 section 8) carries `duplicate: true`, which adds no `next` of its own: the selection
  skips the own login only on a device that opens the organization's one for the session, and elsewhere it still serves.
  Apart from them, under `shared` (ADR-703): every subscription of another owner the user's sessions may use (the
  operator's pool, an organization's share; the hub's `shared`, none from an older hub),
  grouped by the organization it is usable through (ADR-754, `shared_org`: the first organization its use names; the
  groups `{org_id, org, providers, subscriptions}` ordered by organization ID with the organization's verified name,
  then the operator's pool with `org_id` and `org` null), each subscription once and most room first - `provider` as
  above (null from an older hub), `title` and `email` (its
  address, opened with the organization's member key), `owner_id` (the user ID of the
  member who shared it, the organization's ID for one it owns, null for the pool; never the owner's member name or
  the subscription's own name), `use` (`pool`, the user's organizations it is shared with), the
  last reading as above without the measuring device, `state`, `mine` (per running window, `five_hour` and `week`, the
  user's requests, tokens, sessions, `token_share` and `estimated_percent`) and `tasks` (the user's tasks with their
  sessions on it in the running week); every one the user's sessions may use, never cut (ADR-788 section 2 l). Nothing
  here changes another owner's subscription: every write above takes an own record.
- `subscriptions add --name [--note] [--automatic [--email]]`: a new record ID and `claude.login` with
  `subscription_id`, `name`, `note` (and `email`) to the device the hub prefers for the purpose `subscription_login`
  (`subscription_parallel` for a login side by side, `subscription_screen` with `--vnc`; `GET /v1/me/devices`, the
  default workgroup first, online only; rule E-58: the hub chooses, the tool shows). Without one `no_device` with
  `reason`: `device_offline` when a device can serve the purpose but none is online (the web's "no device"),
  `login_cli_missing` when a device cannot only because its login program is missing (of either program,
  `devicereq.serving_reason`), `device_outdated` when no device can serve it, `device_not_assigned` without any device
  or when the verified logs do not confirm the chosen one; the answer is the
  authorization link to open in the user's browser; the result names it as `next` with the command that sends the
  code (`subscriptions login --request <id> --code`). With `--automatic` the device signs in through the user's mailbox
  credential and needs no browser. A failure after the command wrote something says what it did, so the caller goes
  on with it instead of adding another subscription: after the login was sent the failure names `subscription_id`,
  `request_id` and as `resume` the command that follows it (`subscriptions check --request <id>`); a failed login of a
  record that exists names `subscription_id` and `resume` `subscriptions login --id <id>`. A failure of the login's own
  send after which it may exist all the same (its answer lost, `hub.may_have_taken_effect`) names its `request_id` and
  `resume` `subscriptions check --request <id>`. A failed login of a record the device was to write left nothing
  behind.
- `subscriptions add --for-org <org>` (its admins): the new subscription belongs to the organization (ADR-1892), with
  every option above; its first subscription also makes the organization's credential key (`orgsubs.ensure_key`).
- `subscriptions add --program` (the owner's order of 2026-12-27): the new subscription is one of the second
  provider, with every option above and below (`program.login`; its device announced `login.program`, and
  `login.program_options` for the options). The device answers `authorize` with the address and the code its user
  enters **there**; the login then ends by itself, so nothing is sent back (`--code` is `login_code`). Its record is
  written only once the login is done: the request itself names the name, note, address, mailbox and registration, and
  the use (`--org`) is set after it, as for the first program (below). The login always names the new ID, also the
  first one of an organization. A login by hand names its account itself, so an address without the automatic login is
  refused (`email`).
- Once a login of an organization's subscription of either provider is done, its account is compared with the
  organization's other ones of that provider (`creds.ended`, `same_account_login`).
- `login`, `rename`, `note`, `mailbox`, `logout` and `remove` do the same with the ID of a subscription of either
  provider, the user's or an organization's, the primary one included; `logout` keeps its name, note, address, mailbox
  and use, and in one of the second provider says why there is no login (`relogin` `logged_out`).
- `use` takes a further subscription of either provider, a person's and an organization's alike (ADR-1882, amendment of
  2026-12-27), a person's primary one too: with its first use it is no primary one any more (amendment of 2026-12-28).
  The user's own sessions run on it with `--own` in every organization, and without it wherever the use releases it: in
  the organizations it names, with the pool in those the pool serves, and in an admin's private organization while
  ADR-1907 is switched on. The user's hosted orchestrator runs on the subscriptions released for an organization the
  user is a member of, without an admin role, and on the own ones only where no organization serves it. Any number of
  the user's subscriptions can have `--own`. An organization's subscription serves its organization once its use names
  it. The hub names it for one of the second provider that comes without a use; one of the first provider without a use
  is measured only. `use --measure` seals the empty use, which serves nobody.
- `subscriptions login --id`: the same for an existing subscription (log in again; name, note, mailbox and use stay);
  `subscriptions login --request <id> [--code]` follows the login of either provider an earlier call started.
- `subscriptions rename --id --name`, `note --id (--note | --clear)`, `logout --id`: the record is opened in memory,
  changed (`logout` drops the access and the refresh token, so the device renews nothing) and sealed again under
  the user's newest `CK` (version + 1, author the actor),
  `PUT /v1/subscriptions/{id}`; one retry after `version_conflict`/`epoch_stale`, and only over a later version of the
  record opened first (`continues`): another record under the same ID is `subscription_replaced`, nothing written.
  The user's own primary record of either provider is written where the hub takes it (`sublist.store`), a new use of
  either by its ID. The provider offers no revocation of a setup token: `logout` answers `revoke_at` (where the user
  revokes it).
- `subscriptions use --id (--measure | [--own | --no-own] [--pool] [--org <org_id>]...)`: which sessions may use the
  subscription (ADR-090 section 3): the sealed `use` of the record and, in the same `PUT`, its plaintext mirror
  for the hub (which tells the devices of those organizations); `--measure` switches every use off. `--pool` counts
  only for a user with the platform role `operator` (the organizations of the root-signed platform log). Every write
  of `rename`, `note`, `logout` and `use` sends the mirror of the use it sealed. A `use` that names an organization
  the record was not released to before brings the account's address sealed for its members (`_released`). A record
  whose use also names the user itself serves the user's own sessions (ADR-1882, "Built: the own sessions as a use"):
  it is shown as `own` true, never as an organization. `--own` gives it that use, and the write says so to the hub
  (`own`), so a hub from before it refuses the write. Without `--own` and `--no-own` the own sessions stay as they
  are, also those of the primary record, which it serves without a use; `--no-own` and `--measure` end them.
  The user's own ID is refused as an organization of `use`, `add` and `add-many` (`_only_organizations`).
- A record that does not verify is listed `unverifiable` with its code and nothing of its body (no name, no use): it
  is never usable and never offered to a session (ADR-082 section 9.14). When its newest version was written by an
  agent of the user that its successor replaced (`author_not_writer`, `resign.Resigner.hint`), `next` names what
  re-signs it (`resign.REPAIR`, the rotation of `CK`); a foreign or revoked author gets no such step. Writes that open
  the current version first (`rename`, `note`, `use`, `logout`, `mailbox`) stay strict.
- `resign_replaced` (after every rotation of `CK`, `credkey`): every further subscription whose newest version a
  replaced agent of the user wrote is opened with the re-signer's rule (`agent_platform.resign`: an agent replaced by
  its successor in the user's own chain, for what it signed before it was replaced) and sealed again by the actor like
  `rename` (version + 1, the use and its mirror unchanged); one that verifies is not written, one that does not open
  that way stays as it is.
- `subscriptions remove --id`: `DELETE /v1/subscriptions/{id}` (`404` counts as done).
- `subscriptions usage [--period five_hour|week|range] [--since] [--until]` (ADR-103): `GET
  /v1/me/subscriptions/usage` - per subscription the span, the measured window, the total (own and workspace
  subscriptions) and per person requests, tokens (input, output, cache read, cache write), sessions, `token_share` and
  `estimated_percent` (an estimate, `estimate` says why); `you` marks the caller, `name` names each person by the
  verified member names of the user's organizations (`PeopleNames`, null when none names them). Own subscriptions
  carry `name` and `email` as `list` shows them; a subscription of the workspace (`workspace`, ADR-896: another
  owner's the user's sessions may use through the user's organizations) lists every person of those organizations'
  use; any other subscription of another owner lists only the caller's row. Each one's `title` is its address, else its
  ID (ADR-1892 section 6e); another owner's further one carries no `owner_id` (ADR-703), another person's primary one
  keeps it.
  `dfx_access` names the command with the consumption per person through DFX access (`billing`, ADR-083). Per person
  `by_session` (ADR-103 sections 5 and 8), only with `--subscription` (that subscription alone), `--session` or
  `--task`, else null with the reason in `by_session` of the answer: every session with its task, first and last use,
  requests and tokens, and the task's `title` where the user reads its workgroup (`readable`; opened like `task
  list`), else null; `--session` and `--task` keep only the use of that session or of that task's sessions (the
  figures stay those of the whole span).
  `people` (the owner's decision of 2026-12-11): every person across the subscriptions, the most consumed first, as
  the hub sends it - `quota_percent` (in percent of one subscription's quota, `unit` says how), `quota_share`,
  `token_share`, the sums, `sessions` and the `subscriptions` the person used -, with `name` and `you` as above;
  `people_total` their figures together; with `--session` or `--task` they are built from the subscriptions and
  people the filter keeps (a person counts only the subscriptions the person is kept on). A chosen span (`range`) is
  ordered and its answer fetched (SUB-USAGE-ORDER, `_usage_answer`); `hub_refused` (`usage_waiting`) when the hub has
  not made it within a minute.
- `session_served` (ADR-103 section 5, for `session show` and `task usage`): the subscriptions that served a session,
  each named as the user may read it (`OwnNames`: an own record as `list` names it; `foreign`: another owner's
  further one by its address, without `owner_id`, ADR-703, another person's primary one with `owner_id`),
  `now` the one in use now or `none` beside the session's `access`, and `unattributed_tokens`; each with its
  `provider` as the hub names it (null from an older hub).

Side by side, with an own mailbox and registration (KOR-73, ADR-100; rule E-33), only with a device that announced
`subscriptions.parallel` (the purpose `subscription_parallel`, for the second program `program_parallel`; `no_device`
as above); every login to such a device names its subscription as the plaintext `slot`, so logins of different
subscriptions do not replace each other:
- `subscriptions add` with `--mailbox-host`, `--mailbox-user`, `--mailbox-email` and the password on stdin
  (`--mailbox-password-stdin`, never on the command line) or the registration (`--register-name`, `--birth-date`,
  `--consent terms|age|marketing`, only what the user gave) sends `claude.login {mode: "automatic", subscription_id,
  name, note?, email?, account?, mailbox?}`, sealed to the device; both mean the automatic login. No record exists
  before its login completed (ADR-1892 section 6e): the device stores it with the login, the mailbox and the address
  the login itself names, and a login that fails leaves nothing behind.
- `--org` (use), with every device: the use is set once the login is done (`use` of the result), as `subscriptions use`
  does. While the login still runs, or when that write failed (`use_failed`), `then` names the command that sets it.
- `subscriptions add-many --file F` (`-` = stdin): a JSON list of at most `MAX_MANY` (200) entries with the same
  fields (`name`, `note`, `email`, `automatic`, `mailbox`, `orgs`, `account`, and `program: true` for one of the
  second program), all checked before anything is sent;
  then every login starts and the tool follows them up to `--wait` seconds, its starts and rounds of reads paced to
  `REQUESTS_PER_MINUTE` (a read the hub refuses for the rate waits and is read again): one result per subscription
  with its step and `next`.
- `subscriptions mailbox --id (... | --clear | --check)`: set or remove the own mailbox of a subscription, or
  let a device check it (`mailbox.check {subscription_id}`); `list` shows its address (`mailbox`), never the
  password. The new login of a record with its own mailbox goes only to such a device as well.
- `subscriptions check --request [--out FILE] [--click X,Y | --relay]`: the state of one login; the newest picture of a
  check for humans (`verify`; the picture of its frame from the hub's relay, `devicereq.picture` - the hub stores no
  pictures, ADR-100 amendment of 2026-12-12) is written to FILE as JPEG, `--click` sends the click of a **person**
  into that picture
  (fractions of its width and height; only when the tool signs as the user itself), `--relay` gives the automation up
  (the device answers the link). The check for humans is done by a person; the platform only carries the click. The
  click of an agent with its own identity is never carried out - the provider's condition, ADR-4749 section 6 - and
  never dropped without a word (D15): the answer is at once `not_done` with the entry `click`
  (`device_request_failed`, `provider_asks_human`), the state of the login and the closest ways. The click goes to the
  hub as the agent's request, so the hub records it and tells the person at once; the device answers it `needs_human`
  and does not click. A hub that does not take it is the second entry `notice` with its own error.
- `subscriptions add|login [--show-page | --out FILE]`: the page of the sign-in for an agent
  (`agent_platform.signinpage`): its address and code in the answer or a file, never in a browser the tool starts, on
  standard error or in a text of the answer. `subscriptions check` and `add-many` take no such option: in a session
  their answer to a login that waits at `authorize` carries neither, and its `next` names `login --request <id> --wait
  0 --show-page`, which answers them.
- Every login's root to such a device says `extended: true`: the tool understands `verify`, `authorize.reason`
  and the new progress stages (`devicereq`).
- `subscriptions add|login --vnc` (ADR-106, only with a device that announced `vnc`):
  the root says `vnc: true`; when the device answers `needs_human` with `vnc_available`, the tool opens the screen of
  the check by VNC on its own (`agent_platform.vnc.take_over`, no link to click) and follows the login again after the
  connection ended; the result carries the connection's outcome under `vnc`.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlencode

from agent_platform import devicereq, refusals, resign, signinpage, subaddresses, sublist, subsummary, vnc, weblinks
from agent_platform.account import Account, Names, unverified
from agent_platform.commands import Context, Tree
from agent_platform.credentials import (
    MAILBOX_FIELDS,
    MAILBOX_KEYS,
    MAILBOX_OPTIONAL,
    MAX_ORGS,
    OAUTH_FIELDS,
    OAUTH_OPTIONAL,
    PROGRAM_SUBSCRIPTION_FIELDS,
    serves_own,
    valid_mailbox,
    valid_program_subscription,
    valid_use,
)
from agent_platform.devicereq import (
    LOGIN_KINDS,
    PROGRAM_LOGIN,
    PROGRAM_LOGIN_PURPOSE,
    PROGRAM_PARALLEL,
    PROGRAM_SCREEN,
    Keys,
    check_wait,
    device_keys,
    finish,
    progress,
    read,
    resume,
    submit,
    wait,
)
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import rate_pause
from agent_platform.orgs import find_org
from agent_platform.reader import excluded
from agent_platform.resign import Resigner, left, time_of
from agent_platform.sessions import metas
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, parse_json, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.wraps import cred_readers
from agent_runner.quota.program_account import account_of, plan_of
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS

KIND = subaddresses.CLAUDE_KIND
PROGRAM_KIND = subaddresses.PROGRAM_KIND
"""The kind of the second agent program's subscription; an organization holds one primary and further ones, each managed
by its ID (ADR-1882, amendments of 2026-12-24 and 2026-12-25)."""
CONCURRENT = frozenset({"version_conflict", "epoch_stale"})
KEY_MISSING = "org_key_missing"
"""An organization's record under an epoch above every epoch of its key the caller holds (`open_own` with `org`;
`agent_platform.orgsubs`, module docstring)."""
REVOKE_AT = "https://claude.ai/settings"
PROGRAM_REVOKE_AT = "https://chatgpt.com/"
"""Where the user ends the logins of a second-program account (its settings, reached from here)."""
FULL = frozenset({"first_program_full", "second_program_full"})
"""The hub's reasons for a new further subscription beyond the program's limit (`size_exceeded`)."""
PRIMARY_NAME = "own sessions"
DEFAULT_WAIT_S = 30
IMAP_PORT = 993
"""The IMAP port of an own mailbox when none is named (IMAP over TLS)."""
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
EMAIL_RE = re.compile(r"^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LIMITS = {"name": 64, "note": 500}
KEPT = (*LIMITS, "use", "mailbox")
"""What a second-program record keeps when its login ends (`logout`)."""
KINDS = ("setup_token", "login_token", "oauth_login")
LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SCOPE_RE = re.compile(r"^[a-z_:]{1,64}$")
RELOGIN = "renewal_refused"
USAGE_PERIODS = ("five_hour", "week", "range")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
ESTIMATE_NOTE = (
    "estimated_percent is an estimate: the provider measures the quota per subscription only; each person's share of"
    " the tokens on the subscription in the window times the measured use of the window"
)
UNIT_NOTE = (
    "quota_percent of people is the consumption in percent of one subscription's quota: the sum of the person's"
    " estimated_percent over the subscriptions with a measured window (100 = one full window of one subscription)"
)
LOGIN, PARALLEL_LOGIN, SCREEN_LOGIN = "subscription_login", "subscription_parallel", "subscription_screen"
"""The purposes of `GET /v1/me/devices` for a login (03-api.md section 4.1; the hub computes which device `can`:
`subscriptions`, with `subscriptions.parallel` - the device keys logins by slot, reads the record's mailbox and knows
`account`, `verify`, `click` and `relay` - and with `vnc` as well)."""


@dataclass(frozen=True)
class LoginForm:
    """What the login of one provider's subscription needs; everything else is the same for every provider."""

    request: str
    """The kind of the device request that carries it."""
    purposes: tuple[str, str, str]
    """The purpose of a plain login, of one with the options (side by side), and with the screen."""
    revoke_at: str
    """Where the user ends a login of the account."""
    switched: bool
    """Only a hub with the feature `multi_agent` on takes it."""
    plan: Callable[[dict[str, Any]], str | None]
    """The plan an opened login names, read only where this provider names it; None when it names none."""
    admits: Callable[[dict[str, Any]], bool]
    """Whether a body is exactly what the contract of this provider's records allows."""


def _stored_plan(body: dict[str, Any]) -> str | None:
    """The plan the record itself holds."""
    plan: str | None = body.get("subscription_type")
    return plan


def _full_login(body: dict[str, Any]) -> bool:
    return contract_body(body)


LOGIN_FORMS = {
    "claude": LoginForm(
        "claude.login", (LOGIN, PARALLEL_LOGIN, SCREEN_LOGIN), REVOKE_AT, False, _stored_plan, _full_login
    ),
    "openai": LoginForm(
        PROGRAM_LOGIN,
        (PROGRAM_LOGIN_PURPOSE, PROGRAM_PARALLEL, PROGRAM_SCREEN),
        PROGRAM_REVOKE_AT,
        True,
        plan_of,
        valid_program_subscription,
    ),
}
"""The login of each provider family of the registry (`agent_runner.subscription_kinds`)."""
REVOKE_PAGES = {entry.kind: LOGIN_FORMS[entry.family].revoke_at for entry in SUBSCRIPTIONS}
REQUESTED_KINDS = {LOGIN_FORMS[entry.family].request: entry.kind for entry in SUBSCRIPTIONS}
"""The kind of a login's request -> the kind of the record it fills."""


def login_form(kind: str) -> LoginForm:
    """The `LoginForm` of a record kind."""
    return LOGIN_FORMS[BY_KIND[kind].family]


OPTIONS = ("email", "account", "mailbox")
"""The options of a login besides its labels (`LIMITS`)."""
CONSENTS = ("terms", "age", "marketing")
DATE_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
ENTRY_FIELDS = frozenset({"name", "note", "email", "automatic", "mailbox", "orgs", "account", "program"})
ACCOUNT_FIELDS = frozenset({"name", "birth_date", "consents"})
MAX_MANY = 200
"""At most this many entries of `add-many` (the subscriptions a user may hold, `agent_hub.credentials.records`)."""
REQUESTS_PER_MINUTE = 300
"""The requests of `add-many` per minute at most, its starts and its reads of the open logins: half of what the hub
allows an agent or a browser session (`agent_hub.http.limits.SESSION_PER_MINUTE`, a bucket of 600 that refills 10 a
second), so 200 logins started and followed leave room for the rest."""
START_REQUESTS = 2
"""The requests one start counts as: the login, and the room its later steps need (the use set once it is done)."""
REQUEST_FIELDS = ("name", "note", "email", "account", "mailbox")
"""The fields of an entry its login carries, sealed to the device; the use (`orgs`) follows the login."""
MAX_FILE = 1024 * 1024
STEPS = frozenset({"authorize", "verify", "done", "failed"})
Target = tuple[str, Keys, bool]
"""A device for logins: its ID, its keys and whether it takes the options of a login (`subscriptions.parallel`, for the
second program `login.program_options`)."""


class Unverifiable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def label(value: object, most: int) -> bool:
    """A name or note: 1..most characters, no control character."""
    return isinstance(value, str) and 0 < len(value) <= most and all(ord(char) >= 0x20 for char in value)


def _valid_login(body: dict[str, Any]) -> bool:
    """The fields of a full login (KOR-71, ADR-092), each optional."""
    scopes = body.get("scopes", [])
    return (
        all(
            name not in body or (isinstance(body[name], str) and bool(TOKEN_RE.fullmatch(body[name])))
            for name in ("token", "refresh_token")
        )
        and isinstance(scopes, list)
        and all(isinstance(item, str) and SCOPE_RE.fullmatch(item) for item in scopes)
        and all(
            name not in body or (isinstance(body[name], str) and bool(LABEL_RE.fullmatch(body[name])))
            for name in ("subscription_type", "rate_limit_tier")
        )
        and body.get("relogin", RELOGIN) == RELOGIN
    )


def valid_body(body: object) -> bool:
    """A body of `contracts/credentials/claude_subscription.json`. Fields this version does not know are kept as they
    are (a later version may add some; they are sealed again unchanged)."""
    if not isinstance(body, dict) or not {"email", "kind"} <= set(body):
        return False
    email = body["email"]
    return (
        body["kind"] in KINDS
        and (email is None or (isinstance(email, str) and len(email) <= 254 and bool(EMAIL_RE.fullmatch(email))))
        and _valid_login(body)
        and ("expires_at" not in body or isinstance(body["expires_at"], str))
        and all(name not in body or label(body[name], most) for name, most in LIMITS.items())
        and ("use" not in body or valid_use(body["use"]))
        and ("mailbox" not in body or (isinstance(body["mailbox"], dict) and valid_mailbox(body["mailbox"])))
    )


MAX_SCOPES = 32
UUID7_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
IMAP_USER_RE = re.compile(r"^[ -~]{1,256}$")


def _text(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _address(value: object) -> bool:
    return _text(value, EMAIL_RE) and len(str(value)) <= 254


def _contract_time(value: object) -> bool:
    try:
        parse_time(value)
    except CryptoError:
        return False
    return True


def _contract_use(value: object) -> bool:
    """`use` of the contract: exactly `pool` (a boolean) and `orgs` (at most `MAX_ORGS` UUIDv7, each at most once:
    `uniqueItems`)."""
    if not isinstance(value, dict) or set(value) != {"pool", "orgs"} or not isinstance(value["pool"], bool):
        return False
    orgs = value["orgs"]
    return (
        isinstance(orgs, list)
        and len(orgs) <= MAX_ORGS
        and all(_text(org, UUID7_RE) for org in orgs)
        and len(set(orgs)) == len(orgs)
    )


def _contract_mailbox(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != MAILBOX_KEYS:
        return False
    port, password = value["imap_port"], value["imap_password"]
    return (
        _text(value["imap_host"], HOST_RE)
        and type(port) is int
        and 1 <= port <= 65535
        and _text(value["imap_user"], IMAP_USER_RE)
        and isinstance(password, str)
        and 1 <= len(password) <= 1024
        and _address(value["email"])
    )


def _scopes(value: object) -> bool:
    return isinstance(value, list) and len(value) <= MAX_SCOPES and all(_text(item, SCOPE_RE) for item in value)


CONTRACT: dict[str, Callable[[object], bool]] = {
    "token": lambda value: _text(value, TOKEN_RE),
    "email": lambda value: value is None or _address(value),
    "kind": lambda value: isinstance(value, str) and value in KINDS,
    "expires_at": _contract_time,
    "refresh_token": lambda value: _text(value, TOKEN_RE),
    "scopes": _scopes,
    "subscription_type": lambda value: _text(value, LABEL_RE),
    "rate_limit_tier": lambda value: _text(value, LABEL_RE),
    "relogin": lambda value: isinstance(value, str) and value == RELOGIN,
    "name": lambda value: label(value, LIMITS["name"]),
    "note": lambda value: label(value, LIMITS["note"]),
    "use": _contract_use,
    "mailbox": _contract_mailbox,
}
"""The check of each field of `contracts/credentials/claude_subscription.json`: its type, pattern, lengths, enum,
bounds and, for `use` and `mailbox`, their own fields (`additionalProperties` false, every required one)."""
REQUIRED = ("email", "kind")


def contract_body(body: object) -> bool:
    """Exactly what `contracts/credentials/claude_subscription.json` allows, every constraint of it: an object, its
    required fields (`REQUIRED`), no field it does not name and each field as `CONTRACT` checks it (`expires_at` in the
    time form of a signed header, at most `MAX_SCOPES` scopes, `use.orgs` at most `MAX_ORGS` UUIDv7, each at
    most once). The address writers (`agent_platform.subaddresses`, ADR-1892) admit only such a body.
    The commands that only show a login and the opening of the rotation of `CK` check the same but for a field a later
    version added and for the own mailbox, which may be any body of `contracts/credentials/mailbox.json` (`readable`);
    every other operation keeps the lenient `valid_body`, which keeps such a field."""
    return (
        isinstance(body, dict)
        and all(name in body for name in REQUIRED)
        and set(body) <= set(CONTRACT)
        and all(CONTRACT[name](value) for name, value in body.items())
    )


NAMED_FIELDS = frozenset(CONTRACT) | PROGRAM_SUBSCRIPTION_FIELDS
"""Every field the contract of any kind names."""
NAMED_INSIDE = {"use": frozenset({"pool", "orgs"}), "mailbox": MAILBOX_FIELDS | MAILBOX_OPTIONAL}
"""The fields inside the parts of a body, for every kind alike; those of `mailbox` are the ones of
`contracts/credentials/mailbox.json` (`any_mailbox`)."""
NAMED_IN_MAILBOX = {"use": frozenset({"wgs"}), "oauth": OAUTH_FIELDS | OAUTH_OPTIONAL}


def _only_named(found: dict[str, Any], parts: dict[str, frozenset[str]]) -> None:
    """Replaces each of `parts` in `found` by a copy with its named fields alone."""
    for part, names in parts.items():
        if isinstance(value := found.get(part), dict):
            found[part] = {name: item for name, item in value.items() if name in names}


def named_part(body: dict[str, Any]) -> dict[str, Any]:
    """The body without the fields no contract names, those a later version added, also inside `use` and `mailbox`. One
    that only the contract of another kind names stays, so the check of the own kind refuses it."""
    found = {name: value for name, value in body.items() if name in NAMED_FIELDS}
    _only_named(found, NAMED_INSIDE)
    if isinstance(box := found.get("mailbox"), dict):
        _only_named(box, NAMED_IN_MAILBOX)
    return found


def any_mailbox(admits: Callable[[dict[str, Any]], bool], body: dict[str, Any]) -> bool:
    """Whether `admits` allows the `named_part` of the body, whose own mailbox may be any `valid_mailbox`: `add-many`
    stored such ones (with `name`, `smtp_host` or `oauth`, say) before it took the fields of the contract alone, and
    their logins work."""
    found = named_part(body)
    if "mailbox" in found:
        box = found.pop("mailbox")
        if not isinstance(box, dict) or not valid_mailbox(box):
            return False
    return admits(found)


def readable(kind: str, body: dict[str, Any]) -> bool:
    """Whether a caller that only shows or judges a login may read this body: but for its mailbox (`any_mailbox`) its
    `named_part` is exactly what the contract of the signed `kind` allows, so never the login of another kind."""
    return any_mailbox(login_form(kind).admits, body)


def writable(kind: str, body: dict[str, Any]) -> bool:
    """Whether a command that changes a login takes this body (`open_own` without `added`)."""
    return valid_program_subscription(body) if kind == PROGRAM_KIND else valid_body(body)


# --- the hub's list and records ---

FIRST_PROVIDER = sublist.FIRST_PROVIDER
"""The provider of the records of `KIND` (`provider` of the hub's lists)."""
PROVIDERS = {entry.kind: entry.family for entry in SUBSCRIPTIONS}
"""The kind of a record -> its provider."""
UNKNOWN_PROVIDER = "unknown"
SUMMARY_COUNTS = (
    "a line of `summary` counts a category of the page, not a list of this answer: `DFX Workspace` counts every"
    " subscription your sessions may use - those under `shared` and the own ones released for sessions; an own one that"
    " does not verify is in the list with its `status` and counts in no line -, `View only` the own ones that are only"
    " measured; `providers` counts exactly the entries listed beside it"
)
"""What the counts of `summary` are, so that nobody compares them with the length of a list."""


def _shared_meta(item: object) -> dict[str, Any]:
    """A row of `shared` (ADR-703; `response_invalid` when malformed): its `via` names the pool and a list of
    organization IDs, and an `owner_id` (ADR-754) only beside an organization."""
    via = item.get("via") if isinstance(item, dict) else None
    orgs = via.get("orgs") if isinstance(via, dict) else None
    owner = item.get("owner_id") if isinstance(item, dict) else None
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or not isinstance(via, dict)
        or not isinstance(via.get("pool"), bool)
        or not isinstance(orgs, list)
        or not all(isinstance(org, str) for org in orgs)
        or not (owner is None or (isinstance(owner, str) and bool(orgs)))
        or not (item.get("reading") is None or isinstance(item.get("reading"), dict))
        or not isinstance(item.get("provider", FIRST_PROVIDER), str)
        or not isinstance(item.get("mine"), dict)
        or not isinstance(item.get("tasks"), list)
        or not isinstance(item.get("tasks_truncated", False), bool)
    ):
        raise unverified("response_invalid")
    return item


def _older_figures(account: Account) -> dict[str, Any]:
    """The figures in the form of a hub before the one list, for what the own login of the second provider needs."""
    return subsummary.ordered(account, subsummary.ROUTE, {}, waiting="summary_waiting")


def listing(
    account: Account, stored: dict[str, dict[str, Any]] | None = None, *, needs: bool = False
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`GET /v1/me/subscriptions`: the own records of both providers (`sublist.mine`) and `shared` - every subscription
    of other owners the user's sessions may use (ADR-703, ADR-788; none from an older hub, whose `shared_truncated` is
    not read); `response_invalid` when malformed. `stored` receives the address entries of the own records by their ID
    (`own_addresses`), for a record that names no address itself. `needs`: the caller shows what each record needs,
    which an older hub names of the second provider's in its figures alone (`sublist.mine`)."""
    answer = sublist.mine(account, (lambda: _older_figures(account)) if needs else None)
    if stored is not None:
        stored.update(subaddresses.stored_entries(answer, "own_addresses"))
    shared = answer.get("shared", [])
    if not isinstance(shared, list):
        raise unverified("response_invalid")
    own = [sublist.checked(item) for item in rows_of(answer, "subscriptions")]
    return own, [_shared_meta(item) for item in shared]


def listed(account: Account) -> list[dict[str, Any]]:
    """The own records of `GET /v1/me/subscriptions` (`response_invalid` when malformed)."""
    return listing(account)[0]


def fetch(account: Account, record_id: str) -> dict[str, Any] | None:
    """`GET /v1/subscriptions/{id}`, of either provider (`sublist.fetch`); None when the record is gone."""
    return sublist.fetch(account, record_id)


def _org_author_key(account: Account, org: str, author: object) -> bytes:
    """The key of a writer of an organization's subscription (ADR-1892): a reader of the organization's credential
    key in its verified log - an active admin, an admin's agent that is not revoked, a device of the organization -,
    or the actor; `author_not_writer` otherwise."""
    if author == account.actor:
        return account.key_of(account.actor)
    log = account.org_log(org)
    found = log.state.principals.get(author) if isinstance(author, str) else None
    if found is None or author not in cred_readers([log.state], org, excluded(account, log)):
        raise Unverifiable("author_not_writer")
    return b64u_decode(found.sig, 32)


def _author_key(account: Account, header: dict[str, Any], resigner: Resigner | None, org: str | None = None) -> bytes:
    """The key of the user, the actor, any other active agent of the user (ADR-432) or an entitled device; with
    `resigner` also of a replaced agent of the user (`agent_platform.resign`); `author_not_writer`
    otherwise. For an organization's subscription (`org`, ADR-1892) the readers of the organization's key."""
    author = header.get("author")
    if org is not None:
        return _org_author_key(account, org, author)
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    sibling = account.sibling_key(author)
    if sibling is not None:  # any other active agent of the user (ADR-432)
        return sibling
    found = device_keys(account, author) if isinstance(author, str) else None
    if found is not None:
        return found[1]
    key = None if resigner is None else resigner.key(author, time_of(header), header.get("epoch"))
    if key is None:
        raise Unverifiable("author_not_writer")
    return key


def _left_above(account: Account, org: str, header: dict[str, Any], record: Any, keys: dict[int, bytes]) -> bool:
    """An organization's record whose author left (no reader now) under an epoch above every one in `keys`: the key
    case of `agent_platform.orgsubs` (`orgsubs.above_held`), not a foreign author."""
    from agent_platform import orgsubs  # noqa: PLC0415 - orgsubs imports this module

    return orgsubs.above_held(account.org_log(org), org, header.get("author"), record, keys)


def open_own(
    account: Account,
    record_id: str,
    answer: dict[str, Any],
    keys: dict[int, bytes],
    resigner: Resigner | None = None,
    *,
    org: str | None = None,
    kind: str = KIND,
    added: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The checked header and body of an own subscription record (module docstring), or with `org` of one of that
    organization (ADR-1892), whose signed `kind` and body are of the program the caller expects; `Unverifiable`
    otherwise. Only the re-seal after a rotation (`resign_replaced`) passes
    `resigner`. A record of an organization under an epoch above every one in `keys` is `org_key_missing`
    (`agent_platform.orgsubs`, module docstring), also when its author left (`_left_above`); every other epoch the
    caller lacks is `epoch_stale`, every other author `author_not_writer`. With `added` a field a later version added
    refuses no body and any valid mailbox passes (`any_mailbox`): only for a caller that never writes it."""
    owner = account.user_id if org is None else org
    record = answer.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    if (
        answer.get("owner_id") != owner
        or not isinstance(header, dict)
        or (header.get("id"), header.get("owner"), header.get("kind")) != (record_id, owner, kind)
    ):
        raise Unverifiable("header_invalid")
    try:
        key = _author_key(account, header, resigner, org)
    except Unverifiable as error:
        if org is not None and error.code == "author_not_writer" and _left_above(account, org, header, record, keys):
            raise Unverifiable(KEY_MISSING) from None
        raise
    try:
        checked = verify_credential(record, key)
        epoch = int(str(checked["epoch"]))
        if org is not None and epoch > max(keys, default=0):
            raise Unverifiable(KEY_MISSING)
        ck = keys.get(epoch)
        if ck is None:
            raise Unverifiable("epoch_stale")
        body = parse_json(open_credential(ck, record, key))
    except CryptoError as error:
        raise Unverifiable(error.code) from None
    takes = partial(writable, kind)
    if not isinstance(body, dict) or not (any_mailbox(takes, body) if added else takes(body)):
        raise Unverifiable("params_invalid")
    return checked, body


def open_shown(
    account: Account,
    record_id: str,
    answer: dict[str, Any],
    keys: dict[int, bytes],
    *,
    kind: str,
    org: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """`open_own` for a command that only shows the login: of either kind it opens exactly a `readable` body, so one
    with a field a later version added too; `Unverifiable` with `params_invalid` for any other. The caller names the
    kind: none stands for the other."""
    header, body = open_own(account, record_id, answer, keys, org=org, kind=kind, added=True)
    if not readable(kind, body):
        raise Unverifiable("params_invalid")
    return header, body


OWN_SESSIONS = "own_sessions"
"""What the tool names as the use of a record that serves the user's own sessions and nobody else (`shown_own`)."""


@dataclass(frozen=True)
class OwnRecord:
    """One of the user's own records as the hub serves it by its ID (`own_records`): its row of the list (None: the
    list leaves it out) and what it holds; `header` and `body` are None when it does not open. The address the hub keeps
    beside it is not among them: the list was read before the record and may speak of another one of the same ID. So
    `mirror`, the use the hub names of it, is only one confirmed for this record (`_mirrored_use`), None without."""

    id: str
    kind: str
    primary: bool
    row: dict[str, Any] | None
    seen: sublist.Seen | None
    header: dict[str, Any] | None
    body: dict[str, Any] | None
    mirror: dict[str, Any] | None = None

    def login(self) -> dict[str, Any] | None:
        """The body for a caller that only shows or judges the login: None also when the contract of the signed kind
        does not allow it (`readable`), so never the login of another kind."""
        return self.body if self.body is not None and readable(self.kind, self.body) else None

    def clear(self) -> None:
        """Forgets what the record holds."""
        if self.body is not None:
            self.body.clear()

    def use(self) -> dict[str, Any]:
        """Whom the record serves by its use: the sealed one, else the hub's mirror of it, else nobody."""
        for use in (None if self.body is None else named_part(self.body).get("use"), self.mirror):
            if use is not None and valid_use(use):
                return dict(use)
        return {"pool": False, "orgs": []}

    def serves(self) -> bool:
        """Whether any session may use the record; one that is only measured serves none."""
        use = self.use()
        return self._marked() or bool(use["pool"] or use["orgs"])

    def shown(self, account: Account) -> object:
        """The use as the tool shows it (`shown_own`)."""
        return shown_own(account, self.use(), marked=self._marked())

    def _marked(self) -> bool:
        """The record is the primary one and serves the own sessions (`serves_own`); one that does not open is taken for
        one that does."""
        if self.body is None or self.header is None:
            return self.primary
        return self.primary and serves_own(self.kind, str(self.header["owner"]), self.body)


def _serves(use: object) -> bool:
    """A valid use that names somebody."""
    return isinstance(use, dict) and valid_use(use) and bool(use["pool"] or use["orgs"])


def _mirrored_use(account: Account, row: dict[str, Any], seen: sublist.Seen | None) -> dict[str, Any] | None:
    """The hub's mirror of the use of a record that was opened as `seen` and seals none, for this record alone: `row`
    was read before the record, and the record before it under the same ID may have served somebody. So a mirror that
    names somebody counts only when the list, read again after the record was opened, still names one and the record has
    the same signature after that list; else None, which is nobody. Nothing more is read for a row that names nobody."""
    if seen is None or not _serves(row.get("use")):
        return None
    later = next((item for item in listed(account) if item["id"] == row["id"]), None)
    again = None if later is None else fetch(account, row["id"])
    if later is None or again is None or sublist.seen(again.get("record")) != seen:
        return None
    use = later.get("use")
    return dict(use) if isinstance(use, dict) else None


def own_records(
    account: Account, kinds: Collection[str], stored: dict[str, dict[str, Any]] | None = None
) -> Iterator[OwnRecord]:
    """Every own record of `kinds`, opened one after the other: those of the list and those only `own_addresses` names,
    because the list leaves out a record before its first measurement and one of an unknown account. Whether a record
    is the primary one says the hub's answer for it, and whom one without a sealed use serves its confirmed mirror
    (`_mirrored_use`). One removed since the list is passed over; the caller clears the body. `stored` receives the
    address entries of the list (`listing`) before the first record, for a caller that only shows them; one that
    decides by an address reads it after the record (`OwnRecord`)."""
    entries: dict[str, dict[str, Any]] = {} if stored is None else stored
    listed_rows, _shared = listing(account, entries)
    rows = {str(row["id"]): row for row in listed_rows if row["kind"] in kinds}
    found = {record_id: str(row["kind"]) for record_id, row in rows.items()}
    found.update({key: str(entry["kind"]) for key, entry in entries.items() if entry.get("kind") in kinds})
    keys = account.cred_keys() if found else {}
    for record_id, kind in found.items():
        answer = fetch(account, record_id)
        if answer is None:
            continue
        header: dict[str, Any] | None = None
        body: dict[str, Any] | None = None
        with contextlib.suppress(Unverifiable):
            header, body = open_own(account, record_id, answer, keys, kind=kind, added=True)
        primary, seen, row = answer.get("primary") is True, sublist.seen(answer.get("record")), rows.get(record_id)
        mirror = None
        if not primary and row is not None and body is not None and "use" not in body:
            mirror = _mirrored_use(account, row, seen)
        yield OwnRecord(
            id=record_id,
            kind=kind,
            primary=primary,
            row=row,
            seen=seen,
            header=header,
            body=body,
            mirror=mirror,
        )


def explain(error: PlatformError) -> None:
    """Names the reason of a hub refusal about a subscription in the failure, so its `next` says what to do: the limit
    of a program (`FULL`), a further second-program subscription while the switch is off (`program_exists` for a move,
    `program_further_off` for a login), a device whose runner keeps only one of them (`program_device_outdated`) and a
    write without the account's address (`address_required`). The hub's `detail` itself is never printed."""
    code, reason = error.fields.get("hub_error"), error.detail.get("reason")
    if code == "size_exceeded" and reason in FULL:
        error.fields["reason"] = str(reason)
    elif code == "conflict" and reason == "exists":
        error.fields["reason"] = "program_exists"
    subaddresses.explain_required(error)


def explain_login(error: PlatformError) -> None:
    """`explain` for the send of a second-program login that names its subscription (`slot`)."""
    explain(error)
    code = error.fields.get("hub_error")
    if code == "peer_outdated":
        error.fields["reason"] = "program_device_outdated"
    elif code == "request_invalid" and error.detail.get("pointers") == ["/slot"]:
        error.fields["reason"] = "program_further_off"


def _reading(meta: dict[str, Any]) -> dict[str, Any]:
    """The last reading as the overview of KOR-68 shows it: the weekly and the five-hour window."""
    reading = meta.get("reading")
    if not isinstance(reading, dict):
        # listed without a reading: its measurement failed, with the cause (ADR-1892 section 6d)
        return {"measured_at": None, "failure": subsummary.failure_of(meta.get("failure"))}
    windows = {
        item.get("window"): item
        for item in reading.get("windows") or []
        if isinstance(item, dict) and isinstance(item.get("window"), str)
    }
    week, window = windows.get("seven_day", {}), windows.get("five_hour", {})
    failure = subsummary.failure_of(meta.get("failure"))  # a later measurement that failed, beside the reading
    return {
        **({} if failure is None else {"failure": failure}),
        "week_percent": week.get("used_percent"),
        "week_resets_at": week.get("resets_at"),
        "window_percent": window.get("used_percent"),
        "window_resets_at": window.get("resets_at"),
        "measured_at": reading.get("fetched_at"),
        "device_id": reading.get("device_id"),
    }


UNKNOWN_PLAN = "unknown"
"""The `type` of a plan the login does not name, of either provider."""


def _plan(kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """The plan of an opened login of `kind`: the type its provider's login names (`LoginForm.plan`), else
    `UNKNOWN_PLAN`, and the tier where the record holds one (`rate_limit_tier`)."""
    return {"type": login_form(kind).plan(body) or UNKNOWN_PLAN, "tier": body.get("rate_limit_tier")}


UNCHECKED = "unchecked"
"""The status of a login whose need an older hub's figures did not say (`sublist.UNREAD`)."""


def _status(meta: dict[str, Any], body: dict[str, Any], unreadable: bool) -> str:
    """The status of an opened own record of `list`."""
    need = meta.get("need")
    if isinstance(need, dict):
        # what is to be done (SUB-NEED), never "not readable"
        blocker = need.get("blocker")
        return "renewing" if blocker is None else "check_needed" if blocker == "human_check" else "login_needed"
    if "token" not in body:
        return "relogin" if body.get("relogin") == RELOGIN else "not_logged_in"
    if sublist.UNREAD in meta:
        return UNCHECKED  # no verdict, never "logged in"
    return "login_needed" if unreadable else "logged_in"


def _entry(
    account: Account,
    meta: dict[str, Any],
    keys: dict[int, bytes],
    resigner: Resigner,
    versions: dict[str, tuple[int, str]],
    *,
    exact: bool,
    shown_only: set[str],
) -> dict[str, Any] | None:
    """One own record of `list`; `versions` receives the version of its verified header and its signature (`sig`)
    when it opened (`open_shown`), with `exact` only when its contract allows its body exactly; `shown_only` its ID
    when it opened but no command that changes a login takes its body (`writable`). Whether it is the
    primary one, which decides its use and its name, is what the hub answers with the opened record: the row was read
    before, and the mark may have ended since."""
    answer = fetch(account, meta["id"])
    if answer is None:
        return None
    second, primary = meta["kind"] == PROGRAM_KIND, answer.get("primary") is True
    entry: dict[str, Any] = {
        "id": meta["id"],
        "provider": meta["provider"],
        "primary": primary,
        **_reading(meta),
    }
    try:
        header, body = open_shown(account, meta["id"], answer, keys, kind=meta["kind"])
    except Unverifiable as error:
        # never usable, never offered to a session (ADR-082 section 9.14): no name, no use; the rotation of `CK` as
        # `next` only when it re-signs this record (a replaced agent of the user wrote it)
        hint = resigner.hint(answer.get("record")) if error.code == "author_not_writer" else {}
        return {**entry, "status": "unverifiable", "code": error.code, **hint}
    if not exact or login_form(meta["kind"]).admits(body):
        # only a body the contract allows exactly is admitted to the address writers (ADR-1892)
        versions[str(meta["id"])] = (int(str(header["version"])), str(answer["record"]["sig"]))
    if not writable(meta["kind"], body):
        shown_only.add(str(meta["id"]))
    reading, need = meta.get("reading"), meta.get("need")
    unreadable = isinstance(reading, dict) and reading.get("unreadable") is True
    status = _status(meta, body, unreadable)
    if status == UNCHECKED:
        entry["code"] = meta[sublist.UNREAD]
    use = named_part(body).get("use")
    if use is None and not primary:  # the mirror counts only for the record that was opened
        use = _mirrored_use(account, meta, sublist.seen(answer.get("record")))
    entry.update(
        name=PRIMARY_NAME if primary else body.get("name"),
        note=body.get("note"),
        email=subaddresses.program_address(body) if second else body["email"],
        status=status,
        use=shown_own(account, use, marked=primary and serves_own(meta["kind"], account.user_id, body)),
        login=body.get("kind"),
        expires_at=body.get("expires_at"),
        plan=_plan(meta["kind"], body),
        mailbox=body["mailbox"]["email"] if "mailbox" in body else None,
    )
    if primary and isinstance(body.get("name"), str):
        # the primary record's own name (as on the page)
        entry["record_name"] = body["name"]
    if second:
        # the address is the stored one because the login's token cannot be decoded: said beside it, never silent
        entry.update(subaddresses.fallback_field(subaddresses.address_fallback(body)))
    if status not in ("logged_in", "renewing", UNCHECKED):
        entry["next"] = subsummary.login_command(meta["id"])
    if meta.get("duplicate") is True:
        # HOT-39: the account is already a subscription of one of the user's organizations. The selection skips the own
        # login only on a device that opens that one for the session's organization; elsewhere it still serves. The hub
        # does not say here whether every device does, so the list names no removal as the next step (`guide.md`)
        entry.update(duplicate=True)
    if isinstance(need, dict):
        entry.update(need={"cause": need.get("cause"), "blocker": need.get("blocker")}, since=need.get("since"))
    elif unreadable and status == "login_needed":
        # an older hub names no need: since the refusal
        entry["since"] = reading["fetched_at"] if isinstance(reading, dict) else None
    return entry


def _shared_entry(item: dict[str, Any], opener: subaddresses.Opener | None) -> dict[str, Any]:
    """A subscription of another owner as `list` shows it (module docstring): its `title`, the address the hub returns
    with its row opened with the organization's member key (`subaddresses.named`; owner order of 2026-12-23), and its
    owner's ID - never its owner's member name and never its own name."""
    reading = _reading(item)
    reading.pop("device_id", None)
    owner = item.get("owner_id")
    title = {} if opener is None else subaddresses.named(opener, item["id"], item.get("address"))
    return {
        "id": item["id"],
        # null from an older hub, which lists both programs' records here without saying which
        "provider": item.get("provider"),
        **title,
        "owner_id": owner,
        "use": item["via"],
        **reading,
        "state": item.get("state"),
        "mine": item["mine"],
        "tasks": item["tasks"],
        # the hub's bound of sessions left some out (ADR-086 section 2); false from an older hub
        "tasks_truncated": item.get("tasks_truncated", False),
    }


def provider_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    """How many of `entries` each provider has, by its ID (`provider`, `claude` or `openai`) in alphabetical order; an
    entry an older hub names none for counts under `unknown`. The counts add up to the entries."""
    found = Counter(str(entry.get("provider") or UNKNOWN_PROVIDER) for entry in entries)
    return dict(sorted(found.items()))


def _most_room(item: dict[str, Any]) -> tuple[bool, float, str]:
    return item.get("week_percent") is None, item.get("week_percent") or 0.0, item["id"]


def shared_org(via: dict[str, Any]) -> str | None:
    """The organization a subscription of another owner is listed under (ADR-754): the first of the organizations its
    use names (`via.orgs`, which the hub sorts by ID), None when only the operator's pool makes it usable. The page
    groups by the same rule (`sharedOrg` of `web/src/core/subscriptions/subscriptions.ts`)."""
    orgs = sorted(via["orgs"])
    return orgs[0] if orgs else None


def _org_names(account: Account, org: str) -> Names | None:
    """The verified names of one organization of a shared subscription, None when they cannot be read now (its log or
    its profile events do not verify, the hub refuses): that organization's group stays unnamed and the list
    goes on (`Account.display_name` reads names the same way). No row is named by its owner: its title is its
    address (`_shared_entry`)."""
    try:
        return account.names(org)
    except PlatformError as error:
        refusals.not_read("org_name", error, org_id=org)
        return None
    except (KeyError, TypeError):
        refusals.not_read("org_name", unverified("response_invalid"), org_id=org)
        return None


def _shared_groups(
    account: Account,
    shared: list[dict[str, Any]],
    named: bool,
    addresses: dict[str, object] | None = None,
) -> list[dict[str, Any]]:
    """`shared` of `list` (module docstring): one group per organization (`shared_org`), ordered by organization ID,
    with its verified name `org` (`Account.names`; null without one or while its names cannot be read, `_org_names`),
    then the operator's pool (`org_id` and `org` null); each subscription once, most room first, with its `title` and
    its owner's ID, never the owner's member name (`_shared_entry`).
    Without `named` no names and no addresses are read (`org` null, no `title`): for the callers that use the entries
    only; `addresses` then receives the hub's `address` of each row by its ID, for the caller to open."""
    names: dict[str, Names | None] = {}
    grouped: dict[str | None, list[dict[str, Any]]] = {}
    opener = subaddresses.Opener(account) if named and shared else None
    for item in shared:
        org = shared_org(item["via"])
        if org is not None and org not in names:
            names[org] = _org_names(account, org) if named else None
        if addresses is not None:
            addresses[str(item["id"])] = item.get("address")
        grouped.setdefault(org, []).append(_shared_entry(item, opener))
    groups = [
        {
            "org_id": org,
            "org": None if (found := names[org]) is None else found.org,
            "providers": provider_counts(grouped[org]),
            "subscriptions": sorted(grouped[org], key=_most_room),
        }
        for org in sorted(org for org in grouped if org is not None)
    ]
    if None in grouped:
        pool = sorted(grouped[None], key=_most_room)
        groups.append({"org_id": None, "org": None, "providers": provider_counts(pool), "subscriptions": pool})
    return groups


def overview(
    account: Account,
    named: bool = True,
    addresses: dict[str, object] | None = None,
    versions: dict[str, tuple[int, str]] | None = None,
    *,
    needs: bool = False,
    shown_only: set[str] | None = None,
) -> dict[str, Any]:
    """`subscriptions list` (module docstring), most room first (unknown last); the subscriptions of other owners the
    user's sessions may use apart, every one, under `shared` grouped by organization (`_shared_groups`, ADR-754).
    Without `named` the organizations' names and the titles of `shared` are not read (the callers that need the own
    entries only: `subsummary` for `summary` and `history`, `OwnNames`, `kas_mailbox`); `addresses` receives the hub's
    `address` of each shared row (`_shared_groups`); `versions` the version of the verified header and the signature
    of every own record whose body its contract allows exactly (`subaddresses.store` names both in each write).
    With `versions` the `email` of an own entry is the one its record names alone: the stored one comes from the list,
    which was read before the record and may speak of a former record of the same ID and version.
    `shown_only` receives the IDs of the own records that are shown but not changed here (`_entry`).
    `needs`: the caller shows the status of the own entries, for which an older hub may first have to make its figures
    (`listing`); without it such a hub's login of the second provider has a status that says nothing of its need, so
    the caller must not show it. `summary_code`: why those figures could not be read; only then is it there."""
    stored: dict[str, dict[str, Any]] = {}
    found, shared = listing(account, stored, needs=needs)
    keys = account.cred_keys() if found else {}
    opener, owner = subaddresses.Opener(account), subaddresses.Owner(account.user_id, keys)
    resigner = Resigner(account)  # reads the logs only for a record a former author wrote
    seen: dict[str, tuple[int, str]] = {} if versions is None else versions
    exact = versions is not None
    closed: set[str] = set() if shown_only is None else shown_only
    read = (_entry(account, meta, keys, resigner, seen, exact=exact, shown_only=closed) for meta in found)
    entries = [entry for entry in read if entry is not None]
    for entry in entries:
        # the one name of a subscription (owner order of 2026-12-23): its address, else the stored one of its account
        if versions is None and entry.get("email") is None and entry["id"] in seen:
            version = seen[entry["id"]][0]
            entry["email"] = subaddresses.stored_address(opener, owner, stored.get(entry["id"]), version)
        subaddresses.needs_login(entry, subsummary.login_command(entry["id"]))
        entry.update(subaddresses.own_title(entry))
    unread = [meta[sublist.UNREAD] for meta in found if sublist.UNREAD in meta]
    return {
        "providers": provider_counts(entries),
        "subscriptions": sorted(entries, key=_most_room),
        "shared": _shared_groups(account, shared, named, addresses),
        **({"summary_code": unread[0]} if unread else {}),
    }


# --- login on a device ---


def _device(
    account: Account,
    device: str | None,
    *,
    parallel: bool = False,
    screen: bool = False,
    org: str | None = None,
    kind: str = KIND,
) -> Target:
    """The named device when it can serve the login, else the one the hub prefers for it (`devicereq.for_purpose`:
    `subscription_login`, with `parallel` `subscription_parallel`, with `screen` `subscription_screen`, for the second
    program the ones of the same meaning, `LoginForm.purposes`; the default
    workgroup first, online only), with its keys from the verified logs (module docstring). Without one: `no_device`
    with the reason of `devicereq.serving_reason` (`device_not_assigned`, `device_offline`, `login_cli_missing` or
    `device_outdated`)."""
    plain, side, seen = login_form(kind).purposes
    purpose = seen if screen else side if parallel else plain
    if org is not None:  # an organization's subscription (ADR-1892): a device that reads the organization's key
        found, keys, able = devicereq.org_serving_device(account, org, device, purpose)
        return found, keys, side in able
    found, keys, able = devicereq.serving_device(account, device, purpose)
    return found, keys, side in able


def step_shown(found: dict[str, Any]) -> dict[str, Any]:
    """A step as printed: the picture of a check for humans only by its number (`check --out` writes it)."""
    return {"step": "verify", "frame": found["frame"]} if found["step"] == "verify" else found


def _approve(prepared: dict[str, Any], found: dict[str, Any]) -> str:
    """What follows `authorize`: the first program's code goes back; the second one ends by itself once its user
    confirmed."""
    command = f"agent-platform subscriptions login --request {prepared['id']}"
    if prepared["kind"] != PROGRAM_LOGIN:
        return f"the user opens {found['url']} and approves; then `{command} --code` with the shown code on stdin"
    code = f", enters the code {found['user_code']}" if "user_code" in found else ""
    return f"the user opens {found['url']}{code} and approves; then `{command} --wait 120`"


def next_step(prepared: dict[str, Any], found: dict[str, Any]) -> str | None:
    request_id = prepared["id"]
    if found["step"] == "authorize":
        return _approve(prepared, found)
    if found["step"] == "verify":
        return (
            f"a check for humans: a person looks at the picture of `agent-platform subscriptions check --request "
            f"{request_id} --out frame.jpg` and clicks with `--click X,Y` (fractions of its width and height; one "
            "click on the box is enough), or gives up with `--relay`; never let a model answer it. The web cannot "
            'show this login\'s picture (it is sealed to this tool): there, "Log in now" starts a new login instead'
        )
    if found["step"] == "needs_human":
        human = (
            "a person answers the check for humans: `agent-platform subscriptions check --request "
            f"{request_id} --out frame.jpg` writes its picture once the step is `verify`"
        )
        if not found.get("vnc_available"):
            return human
        return f"{human}; or open its screen for your user with `agent-platform vnc --login {request_id}`"
    if found["step"] in ("progress", "waiting", "queued"):
        return f"agent-platform subscriptions check --request {request_id}"
    return None


def _result(record_id: str | None, prepared: dict[str, Any], found: dict[str, Any], org: str | None) -> dict[str, Any]:
    named = {} if record_id is None else {"subscription_id": record_id}
    owner = {} if org is None else {"org_id": org}
    result = {**named, **owner, **finish(prepared, step_shown(found))}
    step = next_step(prepared, found)
    if step is not None:
        result["next"] = step
    return result


def _checked(account: Account, prepared: dict[str, Any], found: dict[str, Any], org: str | None) -> dict[str, Any]:
    """What `creds.ended` adds to a login that is done: an organization's login is compared with its other ones of the
    program (one account, one record)."""
    from agent_platform import creds  # noqa: PLC0415 - creds imports modules that build on this one

    if found["step"] != "done":
        return {}
    return creds.ended(account, prepared, found, org)


def _optional_label(value: object, most: int) -> bool:
    return value is None or label(value, most)


def _account(value: object) -> dict[str, Any]:
    """The data of a new account (`account` of `claude.login`, ADR-100 section 5)."""
    if not isinstance(value, dict) or not set(value) <= ACCOUNT_FIELDS:
        raise PlatformError("invalid_argument", reason="account")
    found: dict[str, Any] = {"name": value.get("name")}
    if not label(found["name"], 100):
        raise PlatformError("invalid_argument", reason="account")
    born = value.get("birth_date")
    if born is not None:
        try:
            date.fromisoformat(born if isinstance(born, str) and DATE_RE.fullmatch(born) else "")
        except ValueError:
            raise PlatformError("invalid_argument", reason="account") from None
        found["birth_date"] = born
    consents = value.get("consents")
    if consents is not None:
        if (
            not isinstance(consents, list)
            or not all(item in CONSENTS for item in consents)
            or len(set(consents)) != len(consents)
        ):
            raise PlatformError("invalid_argument", reason="account")
        found["consents"] = list(consents)
    return found


def _mailbox_body(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PlatformError("invalid_argument", reason="mailbox")
    body = {"imap_port": IMAP_PORT, **value}
    if set(body) != MAILBOX_KEYS or not valid_mailbox(body):
        raise PlatformError("invalid_argument", reason="mailbox")
    return body


def entry_of(raw: object) -> dict[str, Any]:
    """One subscription to add, checked (module docstring): `kind`, `mode` and, when only a device that takes the
    options of a login side by side does, `extended`. `email` is the address the login signs in with; the record carries
    the one the login names."""
    if not isinstance(raw, dict) or not set(raw) <= ENTRY_FIELDS:
        raise PlatformError("invalid_argument", reason="entry")
    if not _optional_label(raw.get("name"), LIMITS["name"]) or not _optional_label(raw.get("note"), LIMITS["note"]):
        raise PlatformError("invalid_argument", reason="label")
    entry: dict[str, Any] = {name: raw[name] for name in ("name", "note") if raw.get(name) is not None}
    if any(not isinstance(raw.get(name, False), bool) for name in ("automatic", "program")):
        raise PlatformError("invalid_argument", reason="entry")
    if raw.get("mailbox") is not None:
        entry["mailbox"] = _mailbox_body(raw["mailbox"])
    if raw.get("account") is not None:
        entry["account"] = _account(raw["account"])
    orgs = raw.get("orgs") or []
    if not isinstance(orgs, list) or not all(isinstance(org, str) and UUID_RE.fullmatch(org) for org in orgs):
        raise PlatformError("invalid_argument", reason="use")
    if len(set(orgs)) > MAX_ORGS:
        raise PlatformError("invalid_argument", reason="use")
    if orgs:
        entry["orgs"] = sorted(set(orgs))
    automatic = raw.get("automatic") is True or "mailbox" in entry or "account" in entry
    email = raw.get("email")
    if email is not None:
        if not _address(email):
            raise PlatformError("invalid_argument", reason="email")
        entry["email"] = email
    entry["kind"] = PROGRAM_KIND if raw.get("program") is True else KIND
    entry["mode"] = "automatic" if automatic else "manual"
    entry["extended"] = "mailbox" in entry or "account" in entry
    _check_email(entry)
    return entry


def _check_email(entry: dict[str, Any]) -> None:
    """The manual login of the second program names its account itself and takes no address (`program.login`)."""
    if entry["kind"] == PROGRAM_KIND and entry["mode"] == "manual" and "email" in entry:
        raise PlatformError("invalid_argument", reason="email")


def org_use(org: str) -> dict[str, Any]:
    """The use of a record that serves the organization `org` alone, the default of an organization's subscription."""
    return {"pool": False, "orgs": [org]}


def own_use(user: str) -> dict[str, Any]:
    """The use of a person's record that serves the person's own sessions alone, in the form of `org_use`."""
    return org_use(user)


def shown_use(account: Account, use: dict[str, Any]) -> dict[str, Any]:
    """A use of the user's own subscription as the tool shows it: `own` true and the organizations alone when it names
    the user itself, the use for the own sessions; every other one as it is."""
    if account.user_id not in use["orgs"]:
        return use
    return {**use, "own": True, "orgs": [org for org in use["orgs"] if org != account.user_id]}


def shown_own(account: Account, use: dict[str, Any] | None, *, marked: bool) -> object:
    """The use of one of the user's records as the tool shows it: `OWN_SESSIONS` for a primary one that serves the own
    sessions (`marked`) and nobody else; every other one names whom it serves (`shown_use`), so nobody who names its use
    anew ends a release the tool did not show."""
    shown = shown_use(account, use or {"pool": False, "orgs": []})
    return OWN_SESSIONS if marked and not (shown["pool"] or shown["orgs"]) else shown


def _only_organizations(account: Account, orgs: list[str]) -> None:
    """Refuses the user's own ID among the organizations of `--org` or an entry: it stands for the own sessions, which
    only `use --own` gives (ADR-1882, "Built: the own sessions as a use")."""
    if account.user_id in orgs:
        raise PlatformError("invalid_argument", reason="use")


def _seal_put(
    account: Account,
    record_id: str,
    version: int,
    body: dict[str, Any],
    keys: dict[int, bytes],
    *,
    org: str | None = None,
    kind: str = KIND,
    named: dict[str, Any] | None = None,
    primary: bool = False,
    same_login: bool = False,
    logout: bool = False,
    after: object = None,
    own: bool = False,
) -> dict[str, Any]:
    """Seal `body` as the next version of the own further subscription under the newest `CK` - with `org` of the
    organization's subscription under the newest epoch of its key (ADR-1892) - and `PUT` it with the mirror of its
    use: the one the body names, for a person's record without one the empty use; an organization's record without one
    names none, and the mirror stays as the hub holds it. `named` is what the write brings of the account's address
    (`address`, `addresses`; `agent_platform.subaddresses`). Only a completed login creates a record (module docstring),
    so there is a stored version. The write says whether its login is the stored one or ended (`same_login`, `logout`,
    `sublist.store`).
    The user's own primary login of either provider (`primary`) goes where the hub takes it, which knows no use.
    `after` is the `ts` of the version it replaces, before which it is never signed (`sublist.signed_at`).
    `own`: this write gives the record the own sessions of the user, which its mirror says. The answer is the hub's with
    the signature of the record written (`sig`)."""
    latest = max(keys)
    fields = new_header(
        id=record_id,
        owner=account.user_id if org is None else org,
        kind=kind,
        version=version + 1,
        epoch=latest,
        author=account.actor,
        ts=sublist.signed_at(kind, after),
    )
    record = seal_credential(keys[latest], fields, body_json(body), account.signer.sig)
    put: dict[str, Any] = {"record": record, "expected_version": version, **(named or {})}
    own_kind = kind if primary and org is None else None
    if own_kind is None and (org is None or "use" in body):
        put["use"] = {**body.get("use", {"pool": False, "orgs": []}), **({"own": True} if own else {})}
    stored = sublist.store(account, record_id, put, own_kind=own_kind, same_login=same_login, logout=logout)
    return {**stored, "sig": record["sig"]}


def owner_keys(account: Account, answer: dict[str, Any]) -> tuple[str | None, dict[int, bytes]]:
    """The organization a record of `GET /v1/subscriptions/{id}` belongs to (None for the user's own) and the keys it
    opens with: the user's `CK` epochs, or those of the organization's key (ADR-1892)."""
    owner = answer.get("owner_id")
    if owner == account.user_id:
        return None, account.cred_keys()
    if not isinstance(owner, str):
        raise unverified("response_invalid")
    return owner, account.org_cred_keys(owner)


def _beside_own(account: Account, body: dict[str, Any], orgs: list[str], *, own: bool | None = None) -> list[str]:
    """What a new use of a record for `orgs` names: the user itself as well for the own sessions. `own` gives or ends
    them; without it (None) they stay as the use of the record's `body` has them by then."""
    kept = account.user_id in _used_orgs(body) if own is None else own
    named = sorted({*orgs, account.user_id}) if kept else orgs
    if len(named) > MAX_ORGS:
        raise PlatformError("invalid_argument", reason="use")
    return named


def _used(account: Account, record_id: str, entry: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The result of the login of a new subscription with the use of its entry (`orgs`): set once the login is done,
    for only then the record exists; before that, or when the write fails, `then` names the command that sets it. A
    failed login leaves nothing to use. The own sessions another device chose meanwhile stay (`_beside_own`)."""
    orgs = entry.get("orgs")
    if not orgs or result.get("step") in (None, "failed"):
        return result
    then = " ".join([f"agent-platform subscriptions use --id {record_id}", *(f"--org {org}" for org in orgs)])
    if result["step"] != "done":
        return {**result, "then": f"once the login is done: {then}"}
    wanted: dict[str, Any] = {"pool": False}

    def edit(body: dict[str, Any]) -> None:
        wanted["orgs"] = _beside_own(account, body, list(orgs))
        body["use"] = dict(wanted)

    try:
        change(account, record_id, edit)
    except PlatformError as error:  # the subscription is logged in: its use alone is missing
        refusals.refuse("use", error, subscription_id=record_id)
        return {**result, "use_failed": {"error": error.code, **error.fields}, "then": then}
    return {**result, "use": shown_use(account, wanted)}


def _start_program(
    account: Account, target: Target, record_id: str | None, entry: dict[str, Any], org: str | None = None
) -> dict[str, Any]:
    """Send the `program.login` of `record_id` (None: the owner's primary record, a manual login in the form every
    device takes). The request itself names what the new record holds: no record is written before its login is done."""
    device, keys, side = target
    body: dict[str, Any] = {"kind": entry["kind"]}
    if org is not None:
        body["owner"] = org
    if record_id is not None:
        body["subscription_id"] = record_id
    # an automatic login goes only to a device that takes the options (`_run_login`) and always waits for a person at a
    # check for humans, also the one of the primary record, which the device finds without its ID
    if entry["mode"] == "automatic" or (side and record_id is not None):
        body.update(mode=entry["mode"], extended=True)
    if entry.get("vnc") is True:
        body["vnc"] = True
    body.update({name: entry[name] for name in REQUEST_FIELDS if name in entry})
    try:
        return submit(account, (device, keys), PROGRAM_LOGIN, body, org=org, slot=record_id)
    except PlatformError as error:
        explain_login(error)
        sent = error.fields.get("request_id")  # as in `_start`
        if isinstance(sent, str):
            error.fields["resume"] = f"agent-platform subscriptions check --request {sent}"
        raise


def _start(
    account: Account, target: Target, record_id: str, entry: dict[str, Any], org: str | None = None
) -> dict[str, Any]:
    """Send the `claude.login` of an entry (with its slot to a device that runs logins side by side), which stores the
    record once the login completed; `org`: the login of the organization's subscription (ADR-1892), which names
    it."""
    device, keys, side = target
    body: dict[str, Any] = {"mode": entry["mode"], "subscription_id": record_id}
    if org is not None:
        body["owner"] = org
    if side:
        body["extended"] = True
    if entry.get("vnc") is True:
        body["vnc"] = True
    body.update({name: entry[name] for name in REQUEST_FIELDS if name in entry})
    try:
        return submit(account, (device, keys), "claude.login", body, org=org, slot=record_id if side else None)
    except PlatformError as error:
        explain(error)
        sent = error.fields.get("request_id")  # set by `submit` when the login may have been sent (its answer lost)
        if isinstance(sent, str):
            # the login may run: the failure names it and the command that follows it (`check` answers `not_found`
            # when it was not sent), never a second login or another record
            error.fields["resume"] = f"agent-platform subscriptions check --request {sent}"
        raise


def _resumable(error: PlatformError, record_id: str | None, prepared: dict[str, Any], known: bool) -> PlatformError:
    """A failure after the login was sent (`known`: the record exists already), naming the record, the request and
    the command that goes on with it: a login still running is followed (`subscriptions check --request`), a failed
    one of an existing record starts again for that record (`subscriptions login --id`); a second `add` would start
    another login and another record. A failed login of a record the device was to write left nothing behind. Only a
    failure of the login's own request is the login's (`request_id`): a failed screen take-over (`vnc.open`, `--vnc`)
    leaves the login running, so it is followed and the failure names the login's request."""
    if error.code == "device_request_failed" and error.fields.get("request_id") == prepared["id"]:
        if known and record_id is not None:
            again = f"agent-platform subscriptions login --id {record_id}"
            error.fields.update(subscription_id=record_id, resume=again)
        return error
    if record_id is not None:
        error.fields["subscription_id"] = record_id
    error.fields["request_id"] = prepared["id"]
    error.fields["resume"] = f"agent-platform subscriptions check --request {prepared['id']}"
    return error


def _wait_option(args: Any) -> None:
    check_wait(args.wait)


def needs_screen(account: Account, prepared: dict[str, Any]) -> bool:
    """The device said that a check for humans waits and that its sandbox has a screen (ADR-106)."""
    return any(
        item["status"] == "verified" and item["body"]["step"] == "needs_human" and item["body"]["vnc_available"]
        for item in read(account, prepared)["responses"]
    )


def _run_login(
    account: Account,
    args: Any,
    context: Context,
    record_id: str | None,
    entry: dict[str, Any],
    *,
    parallel: bool = False,
    known: bool = False,
    org: str | None = None,
) -> dict[str, Any]:
    """Send the login of `record_id` (`known`: an existing record, `login --id`; `org`: one of that organization,
    ADR-1892; None: the organization's primary one of the second program) and follow it up to `--wait`; a failure after
    it was sent says what is running (`_resumable`)."""
    kind = entry["kind"]
    form = login_form(kind)
    asked = signinpage.ask(args)
    if form.switched:
        _require_program(account)
    screen = getattr(args, "vnc", False) is True
    wide = parallel or entry["extended"] or screen or (kind == PROGRAM_KIND and entry["mode"] == "automatic")
    target = _device(account, args.device, parallel=wide, screen=screen, org=org, kind=kind)
    # only an automatic login of a stored record is compared with the account it had (`login.requests.own_choice`)
    compared = known and entry["mode"] == "automatic"
    prepared = {**_send(account, target, record_id, {**entry, "vnc": screen}, org), "stored": compared}
    try:
        found = wait(account, prepared, args.wait, STEPS | {"needs_human"})
        taken = None
        if screen and found["step"] in ("needs_human", "verify") and needs_screen(account, prepared):
            # the person takes the check over by VNC; then the login goes on by itself (ADR-106)
            taken = vnc.take_over(account, "login", prepared["id"], prepared["device"], prepared["keys"], org=org)
            found = wait(account, prepared, args.wait, STEPS - {"verify"})
        result = _page(asked, context, prepared, _result(record_id, prepared, found, org), opens=True)
    except PlatformError as error:
        raise _resumable(error, record_id, prepared, known) from None
    if taken is not None:
        result["vnc"] = taken
    result.update(_checked(account, prepared, found, org))
    return result if record_id is None else _used(account, record_id, entry, result)


def _require_program(account: Account) -> None:
    from agent_platform import creds  # noqa: PLC0415 - creds imports modules that build on this one

    if not creds.multi_agent_on(account):
        raise PlatformError("hub_refused", reason="multi_agent_off")


def _browser_text(prepared: dict[str, Any], found: dict[str, Any]) -> str:
    from agent_platform import creds  # noqa: PLC0415 - creds imports modules that build on this one

    return creds.confirm_text(found) if prepared["kind"] == PROGRAM_LOGIN else "authorize the Claude login at"


def _page(
    asked: signinpage.Ask, context: Context, prepared: dict[str, Any], result: dict[str, Any], *, opens: bool
) -> dict[str, Any]:
    """The answer of a step of a login in the caller's form (`agent_platform.signinpage`): an agent asks for the page
    and gets its address and code in the answer or a file, never in a text, a browser's arguments or standard error."""
    command = f"agent-platform subscriptions login --request {prepared['id']}"
    then = (
        f"then `{command} --wait 120` answers how the login ended"
        if prepared["kind"] == PROGRAM_LOGIN
        else f"then `{command} --code` with the code the page shows on stdin"
    )
    return signinpage.shown(
        asked,
        context.environ,
        result,
        what=lambda code: _browser_text(prepared, {} if code is None else {"user_code": code}),
        then=then,
        again=f"{command} --wait 0",
        opens=opens,
    )


def _send(
    account: Account, target: Target, record_id: str | None, entry: dict[str, Any], org: str | None = None
) -> dict[str, Any]:
    """The login of the entry's program."""
    if entry["kind"] == PROGRAM_KIND:
        return _start_program(account, target, record_id, entry, org)
    assert record_id is not None  # only the second program's primary record has no ID here (`_run_login`)
    return _start(account, target, record_id, entry, org)


def _mailbox_option(args: Any, context: Context) -> dict[str, Any] | None:
    """The mailbox of the options (the password from stdin), None when no mailbox option is given."""
    given = (args.mailbox_host, args.mailbox_user, args.mailbox_email)
    if all(value is None for value in given) and not args.mailbox_password_stdin:
        return None
    if any(value is None for value in given) or not args.mailbox_password_stdin:
        raise PlatformError("invalid_argument", reason="mailbox")
    return {
        "imap_host": args.mailbox_host.strip(),
        "imap_port": IMAP_PORT if args.mailbox_port is None else args.mailbox_port,
        "imap_user": args.mailbox_user.strip(),
        "imap_password": context.read_stdin().removesuffix("\n"),
        "email": args.mailbox_email.strip(),
    }


def add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`subscriptions add` (module docstring): an own subscription, or with `--for-org` one the organization owns, of
    the first or with `--program` of the second agent program, with the same options. The login always names the new
    subscription's ID, so it never writes over one that came meanwhile."""
    owner = None if args.for_org is None else uuid_argument(args.for_org)
    raw: dict[str, Any] = {"name": args.name, "note": args.note, "email": args.email, "automatic": args.automatic}
    if not _optional_label(args.name, LIMITS["name"]) or not _optional_label(args.note, LIMITS["note"]):
        raise PlatformError("invalid_argument", reason="label")
    _wait_option(args)
    signinpage.ask(args)  # both forms of the page at once are refused before anything is sent
    raw["program"] = bool(args.program)
    raw["mailbox"] = _mailbox_option(args, context)
    raw["orgs"] = args.org
    if args.register_name is not None or args.birth_date is not None or args.consent:
        found: dict[str, Any] = {"name": args.register_name}
        if args.birth_date is not None:
            found["birth_date"] = args.birth_date
        if args.consent:
            found["consents"] = sorted(set(args.consent), key=CONSENTS.index)
        raw["account"] = found
    entry = entry_of(raw)
    _only_organizations(account, entry.get("orgs", []))
    if owner is not None:
        _ensure_key(account, owner)
    return _run_login(account, args, context, uuid7(), entry, org=owner)


def _plain(entry: dict[str, Any], args: Any) -> bool:
    """A login without any option: nothing to keep in the record and nothing a device must take."""
    options = any(name in entry for name in (*LIMITS, *OPTIONS, "orgs"))
    return not options and entry["mode"] == "manual" and getattr(args, "vnc", False) is not True


def _ensure_key(account: Account, org: str) -> None:
    """The organization has a credential key the caller holds: its first subscription may come before its first key
    (`orgsubs.ensure_key`; `not_admin` for a caller that is no admin of it)."""
    from agent_platform import orgsubs  # noqa: PLC0415 - orgsubs builds on this module

    orgsubs.ensure_key(account, org)


def login(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`subscriptions login`: with `--id` the login of an existing subscription of either program, the user's own or an
    organization's the user is an active admin of (ADR-1892: every admin logs it in alike); with `--request` the login
    an earlier call started (`_follow`). The primary record of the second program is logged in as `program login` does,
    unless an organization's holds something to keep; the first program's names its ID, so a runner that does not keep
    what a primary record holds refuses the login. Every login of a stored record goes only to a device that takes the
    options (`parallel`): another one stores its login without a mailbox the record holds by then."""
    _wait_option(args)
    request, code = getattr(args, "request", None), getattr(args, "code", False) is True
    if (args.id is None) == (request is None) or (code and request is None):
        raise PlatformError("invalid_argument", reason="login_target")
    asked = signinpage.ask(args)
    if request is not None:
        prepared, found = _follow(account, request, args.wait, context.read_stdin().strip() if code else None)
        return _page(asked, context, prepared, found, opens=False)
    entry = entry_of({"email": args.email, "automatic": args.automatic})
    record_id = uuid_argument(args.id)
    answer = fetch(account, record_id)
    if answer is None:
        raise PlatformError("not_found")
    entry["kind"] = sublist.kind_of(answer)
    _check_email(entry)
    org, held = _held(account, record_id, answer)
    # the device itself keeps what a person's primary record holds, without its ID (`program_records.store_login`)
    named = org is not None and (held is None or bool(held & set(KEPT)) or not _plain(entry, args))
    by_id = answer.get("primary") is not True or entry["kind"] == KIND or named
    slot = record_id if by_id else None
    # only a device that keeps every field: what the record holds may change until the login is stored
    found = _run_login(account, args, context, slot, entry, parallel=True, known=True, org=org)
    return {"subscription_id": record_id, **found}


def _held(account: Account, record_id: str, answer: dict[str, Any]) -> tuple[str | None, set[str] | None]:
    """The organization of the record (None: the user's own) and the names of the fields it holds, None for one that
    does not open here: what it holds is unknown, so only a login by its ID is certain to leave it as it is."""
    org, keys = owner_keys(account, answer)
    try:
        _header, body = open_own(account, record_id, answer, keys, org=org, kind=sublist.kind_of(answer))
    except Unverifiable:
        return org, None
    found = set(body)
    body.pop("mailbox", {}).clear()
    body.clear()
    return org, found


def _follow(account: Account, request: str, seconds: int, code: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """`subscriptions login --request`: the login of either program an earlier call started, until it is done; `code`
    is the authorization code of the first program's one (the second program's takes none, its user enters it there).
    Returns the prepared request and the answer."""
    prepared = resume(account, request, LOGIN_KINDS)
    org = prepared["org"]
    if code is not None:
        if prepared["kind"] == PROGRAM_LOGIN:
            raise PlatformError("invalid_argument", reason="login_code")
        if not 1 <= len(code) <= 512 or not all("!" <= char <= "~" for char in code):
            raise PlatformError("invalid_argument")
        # the code of an organization's login names the organization as its root did (ADR-1892, `resume`)
        body = {"code": code} if org is None else {"code": code, "owner": org}
        prepared = submit(account, (prepared["device"], prepared["keys"]), prepared["kind"], body, request, org=org)
    found = wait(account, prepared, seconds, frozenset({"done", "failed"}))
    result = _result(None, prepared, found, org)
    result.update(_checked(account, prepared, found, org))
    return prepared, result


def _entries(account: Account, args: Any, context: Context) -> list[dict[str, Any]]:
    """The checked entries of `add-many --file` (all of them before anything is sent)."""
    try:
        text = context.read_stdin() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")[: MAX_FILE + 1]
        raw = json.loads(text) if len(text) <= MAX_FILE else None
    except (OSError, UnicodeDecodeError, ValueError):
        raw = None
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_MANY:
        raise PlatformError("invalid_argument", reason="file")
    entries = []
    for index, item in enumerate(raw):
        try:
            entries.append(entry_of(item))
            _only_organizations(account, entries[-1].get("orgs", []))
        except PlatformError as error:
            error.fields["entry"] = index
            raise
    return entries


def _followed(context: Context, record_id: str, prepared: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """The result of one login of `add-many` as it was read last. The command takes no option that asks for a page:
    in a session a login that waits at `authorize` carries its address and code in no field and no text, and its
    `next` names the command that answers them (`_page`)."""
    result = {
        "subscription_id": record_id,
        "request_id": prepared["id"],
        "device_id": prepared["device"],
        **step_shown(found),
    }
    step = next_step(prepared, found)
    if step is not None:
        result["next"] = step
    return _page(signinpage.NOT_ASKED, context, prepared, result, opens=False)


def add_many(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """Several subscriptions at once (ADR-100 section 2): every login starts before any is followed; the starts and
    the rounds of reads are paced to `REQUESTS_PER_MINUTE`, and a read the hub refuses for the rate (`rate_limited`)
    waits its `retry_after` and is read again in the next round. The use of every subscription whose login is done is
    set at the end (`_used`). Every result names its `provider`."""
    _wait_option(args)
    entries = _entries(account, args, context)
    kinds = sorted({entry["kind"] for entry in entries})
    if any(login_form(kind).switched for kind in kinds):
        _require_program(account)
    targets = {kind: _device(account, args.device, parallel=True, kind=kind) for kind in kinds}
    started: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []
    results: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(entries):
        if index:
            time.sleep(START_REQUESTS * 60 / REQUESTS_PER_MINUTE)
        record_id = uuid7()
        try:
            started.append((record_id, entry, _send(account, targets[entry["kind"]], record_id, entry)))
        except PlatformError as error:
            started.append((record_id, entry, None))
            refusals.settled(error)  # named below with the others that failed (`_name_failed`)
            results[record_id] = {"subscription_id": record_id, "error": error.code, **error.fields}
    deadline = time.monotonic() + args.wait
    while True:
        open_ones = reads = 0
        for record_id, _entry, prepared in started:
            if prepared is None or (record_id in results and results[record_id]["step"] in ("done", "failed")):
                continue
            reads += 1
            try:
                with account.rate_refusals():  # the rounds pace their reads themselves (docstring)
                    found = progress(read(account, prepared))
            except PlatformError as error:
                pause = rate_pause(error)  # `Retry-After`, else the signed client's fallback
                if pause is None:
                    raise
                time.sleep(pause)
                results.setdefault(record_id, _followed(context, record_id, prepared, {"step": "waiting"}))
                open_ones += 1
                continue
            results[record_id] = _followed(context, record_id, prepared, found)
            open_ones += found["step"] not in STEPS
        if open_ones == 0 or time.monotonic() >= deadline:
            break
        # a round reads every login not yet done or failed (also those waiting at `authorize` or `verify`): rounds far
        # enough apart that the reads of the next one stay within `REQUESTS_PER_MINUTE`
        time.sleep(max(devicereq.POLL_S, reads * 60 / REQUESTS_PER_MINUTE))
    shown = [
        {
            "name": entry.get("name"),
            **_used(account, record_id, entry, results[record_id]),
            "provider": PROVIDERS[entry["kind"]],
        }
        for record_id, entry, _prepared in started
    ]
    _name_failed(results)
    return {"subscriptions": shown}


def _name_failed(results: dict[str, dict[str, Any]]) -> None:
    """The logins of `add-many` that did not happen, in `refused`: refused at the start (`error`) or ended by the device
    (`step` `failed`). One still waiting is no failure: its row says so."""
    failed = {key: row for key, row in results.items() if "error" in row or row.get("step") == "failed"}
    for record_id, row in failed.items():
        fields = {name: value for name, value in row.items() if name not in ("error", "subscription_id")}
        refusal = PlatformError(str(row.get("error", "device_request_failed")), **fields)
        name = refusals.not_done if len(failed) == len(results) else refusals.refuse
        name("login", refusal, subscription_id=record_id)


def _point(text: str) -> dict[str, float]:
    parts = text.split(",")
    try:
        x, y = (float(part) for part in parts)
    except ValueError:
        raise PlatformError("invalid_argument", reason="click") from None
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise PlatformError("invalid_argument", reason="click")
    return {"x": x, "y": y}


def _newest_frame(view: dict[str, Any]) -> dict[str, Any] | None:
    frames = [
        item["body"] for item in view["responses"] if item["status"] == "verified" and item["body"]["step"] == "verify"
    ]
    return frames[-1] if frames else None


def check(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`subscriptions check` (module docstring): the state of one login, its newest picture and the person's click."""
    _wait_option(args)
    if args.click is not None and args.relay:
        raise PlatformError("invalid_argument", reason="click")
    point = None if args.click is None else _point(args.click)
    given = None if getattr(args, "org", None) is None else uuid_argument(args.org)
    prepared = resume(account, args.request, LOGIN_KINDS, org=given)
    org = prepared["org"]  # also without `--org`: the hub's view names the organization of its login (`resume`)
    view = read(account, prepared)
    before = _newest_frame(view)
    if point is not None and account.actor != account.user_id:
        # the provider's check asks for a human (the provider's condition, ADR-4749 section 6): an agent's click is
        # never carried out and never dropped without a word. The agent is answered at once, without waiting for the
        # device: the provider's demand and the closest ways, with the state of the login. The click still goes to
        # the hub as a request of the agent, which the device answers `needs_human` and never carries out: so the hub
        # records it with agent and person and tells the person at once, after its commit (`agent.account_change`,
        # `device_request`). A hub that does not take it is named beside the answer, never instead of it
        attempt: dict[str, Any] = {"click": point}
        if org is not None:
            attempt["owner"] = org
        point = None
        try:
            submit(account, (prepared["device"], prepared["keys"]), prepared["kind"], attempt, prepared["id"], org=org)
        except PlatformError as error:
            refusals.not_done("notice", error, request_id=prepared["id"])
        refusals.not_done(
            "click",
            PlatformError("device_request_failed", failure="human_check", reason="provider_asks_human"),
            request_id=prepared["id"],
        )
    if point is not None or args.relay:
        follow: dict[str, Any] = {"click": point} if point is not None else {"relay": True}
        if org is not None:  # a follow-up of the organization's login names it as its root did (ADR-1892)
            follow["owner"] = org
        submit(account, (prepared["device"], prepared["keys"]), prepared["kind"], follow, prepared["id"], org=org)
        deadline = time.monotonic() + args.wait
        while True:
            view = read(account, prepared)
            frame, found = _newest_frame(view), progress(view)
            newer = frame is not None and (before is None or frame["frame"] > before["frame"])
            if (
                newer
                or found["step"] not in ("verify", "progress", "waiting", "queued")
                or time.monotonic() >= deadline
            ):
                break
            time.sleep(devicereq.POLL_S)
    found = progress(view)
    result = {**finish(prepared, step_shown(found)), **_checked(account, prepared, found, org)}
    frame, shown = _newest_frame(view), view.get("picture")
    # the picture comes from the hub's relay, only while its `verify` is the newest step (ADR-100 amendment of
    # 2026-12-12: the hub stores no pictures)
    if args.out is not None and frame is not None and shown is not None and shown["frame"] == frame["frame"]:
        Path(args.out).write_bytes(base64.b64decode(shown["image"]["data"]))
        result["picture"] = {
            "path": args.out,
            "frame": shown["frame"],
            "width": shown["image"]["width"],
            "height": shown["image"]["height"],
        }
    step = next_step(prepared, found)
    if step is not None:
        result["next"] = step
    # the page of a login that waits at `authorize` is given out only where the caller asks for it (`login --request
    # ... --show-page` or `--out`): in a session this answer carries its address and code in no field and no text
    return _page(signinpage.NOT_ASKED, context, prepared, result, opens=False)


def mailbox(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """Set, remove or check the own mailbox of a subscription (ADR-100 sections 1 and 7), or take it over
    from the KAS account (`--from-kas`, `agent_platform.kas_mailbox`)."""
    _wait_option(args)
    if args.from_kas:
        given = (args.mailbox_host, args.mailbox_port, args.mailbox_user, args.mailbox_email)
        if args.clear or args.check or args.mailbox_password_stdin or any(value is not None for value in given):
            raise PlatformError("invalid_argument", reason="kas_target")
        from agent_platform import kas_mailbox  # noqa: PLC0415 - kas_mailbox builds on this module

        return kas_mailbox.from_kas(account, args, context)
    if args.all_missing or args.dry_run:
        raise PlatformError("invalid_argument", reason="kas_target")
    if getattr(args, "org", None) is not None:
        raise PlatformError("invalid_argument", reason="kas_org_option")
    if args.id is None:
        raise PlatformError("invalid_argument", reason="mailbox")
    found = _mailbox_option(args, context)
    if args.check:
        if args.clear or found is not None:
            raise PlatformError("invalid_argument", reason="mailbox")
        record_id = uuid_argument(args.id)
        answer = fetch(account, record_id)
        org = None if answer is None else owner_keys(account, answer)[0]
        kind = KIND if answer is None else sublist.kind_of(answer)
        device, keys, _side = _device(account, args.device, parallel=True, org=org, kind=kind)
        request: dict[str, Any] = {"subscription_id": record_id}
        if org is not None:  # the own mailbox of an organization's subscription (ADR-1892)
            request["owner"] = org
        prepared = submit(account, (device, keys), "mailbox.check", request, org=org)
        return {"subscription_id": record_id, **finish(prepared, wait(account, prepared, args.wait, STEPS))}
    if args.clear == (found is not None):
        raise PlatformError("invalid_argument", reason="mailbox")
    body_box = None if found is None else _mailbox_body(found)

    def edit(body: dict[str, Any]) -> None:
        body.pop("mailbox", None)
        if body_box is not None:
            body["mailbox"] = dict(body_box)

    result = change(account, uuid_argument(args.id), edit)
    return {**result, "mailbox": None if body_box is None else body_box["email"]}


# --- changes by the owner ---


PINNED_ANY = object()
"""`change(..., owner=PINNED_ANY)`: the record's current owner, whoever it is (the default)."""
OWNERS_WORDS = frozenset({*LIMITS, "use", "mailbox"})
"""The body fields that are no part of the login: its owner's name, note, use and mailbox."""


def _login_of(body: dict[str, Any]) -> dict[str, Any]:
    """The login of a body without its owner's words; an edit that leaves it alone is no new login (`change`)."""
    return {name: value for name, value in body.items() if name not in OWNERS_WORDS}


def _used_orgs(body: dict[str, Any]) -> list[str]:
    """The organizations the use of a record's body names."""
    return list(body.get("use", {}).get("orgs", []))


def _released(
    account: Account, header: dict[str, Any], body: dict[str, Any], before: list[str], org: str | None
) -> dict[str, Any]:
    """`addresses` of a change that releases the record to organizations its use did not name `before`: their members
    see it from this write on, so its address comes with it (ADR-1892 section 6e). The account stays, so nothing else is
    sent and the addresses stored for other organizations stay. A record whose account nobody names is refused
    (`address_unknown`): logging it in stores the address. The user itself, the use for the own sessions, is no
    organization: nobody else sees the record by it."""
    new = [item for item in _used_orgs(body) if item not in before and item != account.user_id]
    if not new:
        return {}
    email = subaddresses.record_address(account, header, body, org)
    if email is None:
        raise PlatformError("invalid_argument", reason=subaddresses.UNKNOWN, subscription_id=str(header["id"]))
    members = subaddresses.own_orgs(account) if org is None else []
    return subaddresses.org_fields(account, str(header["id"]), email, [item for item in new if item in members], new)


class Addressed(NamedTuple):
    """What a write says of its record's account: the address `email` (None: nobody names it, or it is not asked for),
    the fields the write brings of it (`named`), and the organizations of the user that address still has to reach once
    the write is stored, read before it (`orgs`; `subaddresses.store_beyond`)."""

    email: str | None
    named: dict[str, Any]
    orgs: list[str]


def _new_login(account: Account, header: dict[str, Any], email: str | None, keys: dict[int, bytes]) -> Addressed:
    """The account of a write that changes the login of the user's own primary record of either provider - a logout -,
    and its `address` and `addresses`: a hub from before the word `logout` takes the write for a new login
    (`sublist.store`), and none stores it without its account's address (ADR-1892 section 6e). `email` is the one the
    record named before the change or names since, else the stored one is read; a record whose account nobody names is
    refused (`address_unknown`)."""
    record_id = str(header["id"])
    email = email or subaddresses.record_address(account, header, {}, None)
    if email is None:
        raise PlatformError("invalid_argument", reason=subaddresses.UNKNOWN, subscription_id=record_id)
    latest = max(keys)
    sealed_for = subaddresses.SealedFor(record_id, account.user_id, latest, keys[latest])
    further = subaddresses.own_orgs(account)
    return Addressed(email, subaddresses.address_fields(account, sealed_for, email, further=further), further)


def _own_addresses(
    account: Account,
    header: dict[str, Any],
    body: dict[str, Any],
    keys: dict[int, bytes],
    *,
    sig: str,
    email: str | None,
    named: dict[str, Any],
    new_login: bool,
) -> Addressed:
    """The account a write of the user's own record names and the address fields it brings, from `named`, those of its
    release (`_released`). `email` is the address the record named before the edit; `new_login`: the hub takes the write
    for a new login (`_new_login`).

    An edit that gives an address to a record that named none ends no stored one before the write is committed (ADR-1892
    section 6e). When the hub already keeps this address beside the opened record (`sig`), only the missing ones are
    stored before the write, which then names none, so the hub keeps every stored one; a refusal is raised and nothing
    is replaced. The organizations that step had to leave out are the ones the address still has to reach after the
    write. When the hub keeps another address or none, nothing is written before: the write brings the address itself,
    and the hub ends the earlier ones together with the login they belong to."""
    record_id, version = str(header["id"]), int(str(header["version"]))
    given = None if email is not None else subaddresses.body_address(str(header["kind"]), body)
    if new_login:
        return _new_login(account, header, email or given, keys)
    if given is None:
        return Addressed(email, named, [])
    latest, owner = max(keys), subaddresses.Owner(account.user_id, keys)
    sealed_for = subaddresses.SealedFor(record_id, account.user_id, latest, keys[latest])
    entry = subaddresses.stored_entries(sublist.mine(account), "own_addresses").get(record_id)
    stored = subaddresses.stored_address(subaddresses.Opener(account), owner, entry, version)
    if entry is None or stored is None or stored.lower() != given.lower():
        released = [str(item["org_id"]) for item in named.get("addresses", [])]
        further = subaddresses.own_orgs(account)
        return Addressed(given, subaddresses.address_fields(account, sealed_for, given, released, further), further)
    left = subaddresses.store_missing(account, sealed_for, (version, sig), stored, entry)
    return Addressed(stored, named, left)


REPLACED = "subscription_replaced"
"""The reason of a change or move that stopped because another record has the ID by now (`continues`)."""


class ReadRecord(NamedTuple):
    """What tells one opened state of a record from another one of the same ID (`continues`), nothing secret: its kind,
    its version and signature, a digest of its login (None for one that names neither a token nor an address), the
    address of its account in lower case and the account its login names."""

    kind: str
    seen: sublist.Seen
    login: str | None
    address: str | None
    account: str | None


def read_record(kind: str, seen: sublist.Seen, body: dict[str, Any]) -> ReadRecord:
    """The `ReadRecord` of an opened body."""
    address, login = subaddresses.body_address(kind, body), _login_of(body)
    known = bool(login.get("token")) or address is not None
    digest = hashlib.sha256(body_json(login)).hexdigest() if known else None
    login.clear()
    return ReadRecord(kind, seen, digest, None if address is None else address.lower(), account_of(body))


def continues(before: ReadRecord, now: ReadRecord) -> bool:
    """Whether the record opened `now` is the one opened `before`, or a later version of it: a higher version with the
    same login (its owner's words changed), or of the same address and no two different accounts (a renewal, a login
    again). Anything else may be a record deleted and created again under the same ID, or the login of another
    account."""
    if now.seen == before.seen:
        return True
    if now.kind != before.kind or now.seen[0] <= before.seen[0]:
        return False
    if before.login is not None and now.login == before.login:
        return True
    one_account = None in (before.account, now.account) or now.account == before.account
    return before.address is not None and now.address == before.address and one_account


def _continued(before: ReadRecord | None, now: ReadRecord, body: dict[str, Any]) -> ReadRecord:
    """`now`, when it continues the state a refused attempt had opened (`continues`); else nothing is written into it:
    `hub_refused` with `REPLACED`, which is a `version_conflict` for a caller that compares again."""
    if before is None or continues(before, now):
        return now
    body.pop("mailbox", {}).clear()
    body.clear()
    raise PlatformError("hub_refused", hub_error="version_conflict", reason=REPLACED)


WORDS = frozenset({"name", "note"})
OWN_WORDS_OUTDATED = "own_words_device_outdated"


def _first_words(account: Account, kind: str, before: set[str], body: dict[str, Any]) -> None:
    """An edit gave the user's primary record its first name or note: the fields it had `before` hold no name, note or
    use. Then, and only then, the owner's permission for the own sessions is sealed with it (`own_use`), because a
    runner refuses them a named record of the first program without one. One that had a name without a use is not
    given it: it may be a further one its owner only measures."""
    if before & {*WORDS, "use"} or not WORDS & set(body):
        return
    if kind == KIND:
        _own_words(account)
    body["use"] = own_use(account.user_id)


def _last_words(account: Account, kind: str, body: dict[str, Any], *, left_out: bool) -> None:
    """An edit took the last name and note from the user's primary record that `left_out` the own sessions only because
    it had one without a use (`serves_own`): without words it would give them to the own sessions, which nobody chose.
    So the use it had is sealed with it, nobody."""
    if left_out and "use" not in body and serves_own(kind, account.user_id, body):
        body["use"] = {"pool": False, "orgs": []}


def _comparing(compared: sublist.Compared | None) -> dict[str, Any]:
    """The field `compared` of a write that holds only while another record is in its state (`change`)."""
    if compared is None:
        return {}
    return {"compared": {"id": compared[0], "version": compared[1][0], "sig": compared[1][1]}}


def _own_words(account: Account) -> None:
    """The first name or note of the user's primary record of the first program needs every device's runner to know it
    (`devicereq.OWN_WORDS`): an older one takes a record with a name, note or use for a further one, so the own sessions
    would find no access there. `no_device` with the devices that must update first; nothing is written."""
    lacking = devicereq.without_feature(account, devicereq.OWN_WORDS)
    if lacking:
        raise PlatformError("no_device", reason=OWN_WORDS_OUTDATED, devices=lacking)


def _explain_write(error: PlatformError) -> None:
    """Names the reason of a refused change (`change`): the address the hub asks for, or a renewal that still runs."""
    subaddresses.explain_required(error)
    if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == "in_use":
        error.fields["reason"] = "renewal_running"


def _mark_as_use(account: Account, body: dict[str, Any], *, marked: bool) -> None:
    """The body of the user's `marked` primary record gets the use its mark stands for, the own sessions. One that
    leaves them out (`serves_own`) is none: no runner gives it to them, so the edit starts from the use it holds,
    and only `--own` gives them."""
    if marked:
        body["use"] = own_use(account.user_id)


def _gives_own(account: Account, body: dict[str, Any], before: list[str], org: str | None) -> bool:
    """The edited `body` names the user itself, which its use `before` did not: the write gives the own sessions. A
    record of an organization (`org`) cannot, it has none."""
    own = account.user_id in _used_orgs(body) and account.user_id not in before
    if own and org is not None:
        raise PlatformError("invalid_argument", reason="use")
    return own


def change(
    account: Account,
    record_id: str,
    edit: Any,
    resigner: Resigner | None = None,
    *,
    owner: object = PINNED_ANY,
    program_edit: Any = None,
    released: bool = False,
    only: sublist.Seen | None = None,
    compared: sublist.Compared | None = None,
    ends: bool = False,
) -> dict[str, Any]:
    """Open the own subscription, apply `edit(body)` and seal it again (module docstring); its version. With
    `resigner` (only `resign_replaced`) a record of a replaced agent of the user opens as well. `owner` pins the owner
    the caller expects - an organization's ID, or None for the user's own - in every attempt: a record that changed
    owner meanwhile (a transfer) is `hub_refused` with `owner_changed` and nothing is written (`kas_mailbox`).
    `program_edit` is the edit of a subscription of the second provider where it differs. A person's primary record of
    either provider is changed like a further one. `released`: the edit names whom the record serves, which the owner
    chooses for every record: the primary one of either provider is written by its ID with that use, and the hub ends
    its mark; the edit finds in it the use the mark stands for, the own sessions (`_mark_as_use`). The first name or
    note of a primary record seals the owner's permission with it (`_first_words`); the request names no use, which
    would end the mark. Every write names the signature of the record it opened, so one deleted and created again
    meanwhile is `version_conflict` like a newer version. The change is repeated once after that, and only over a later
    version of the record it opened first (`continues`); another record under the ID is never changed (`REPLACED`).
    `only`: the change is made to the record in this state alone, in every attempt; `compared`: and only while that
    other record is in its state (`sublist.Compared`). `_own_addresses` decides how the address an edit gives to a
    record that named none is stored. `ends`: the edit ends the login (`logout`), which the hub is told."""
    opened: ReadRecord | None = None
    for _attempt in range(2):
        answer = fetch(account, record_id)
        if answer is None:
            raise PlatformError("not_found")
        kind = sublist.kind_of(answer)
        # the pinned owner is compared before any key of the record's owner is read
        if owner is not PINNED_ANY and answer.get("owner_id") != (account.user_id if owner is None else owner):
            raise PlatformError("hub_refused", reason="owner_changed")
        if only is not None and sublist.seen(answer.get("record")) != only:
            break
        org, keys = owner_keys(account, answer)
        try:
            header, body = open_own(account, record_id, answer, keys, resigner, org=org, kind=kind)
        except Unverifiable as error:
            raise unverified(error.code) from None
        version, sig = int(str(header["version"])), str(answer["record"]["sig"])
        opened = _continued(opened, read_record(kind, (version, sig), body), body)
        first = released and org is None and answer.get("primary") is True
        marked = first and serves_own(kind, account.user_id, body)
        if marked and body.get("use") == own_use(account.user_id):
            del body["use"]  # sealed with a name for the mark a chosen use ends, no choice of the owner
        before, login_before, fields = _used_orgs(body), _login_of(body), set(body)
        left_out = not serves_own(kind, account.user_id, body)
        email, primary = subaddresses.body_address(kind, body), answer.get("primary") is True and not released
        _mark_as_use(account, body, marked=marked)
        (edit if kind == KIND or program_edit is None else program_edit)(body)
        same = _login_of(body) == login_before
        login_before.clear()
        try:
            own = _gives_own(account, body, before, org)
            if primary and org is None:
                _first_words(account, kind, fields, body)
                _last_words(account, kind, body, left_out=left_out)
            said = Addressed(email, _released(account, header, body, before, org), [])
            if org is None:
                new_login = primary and not same
                said = _own_addresses(
                    account, header, body, keys, sig=sig, email=email, named=said.named, new_login=new_login
                )
            named = {**said.named, "expected_sig": sig, **_comparing(compared)}
            stored = _seal_put(
                account,
                record_id,
                version,
                body,
                keys,
                org=org,
                kind=kind,
                named=named,
                primary=primary,
                same_login=same,
                logout=ends,
                after=header["ts"],
                own=own,
            )
        except PlatformError as error:
            if error.fields.get("hub_error") in CONCURRENT:
                continue
            _explain_write(error)
            raise
        finally:
            body.pop("mailbox", {}).clear()
            body.clear()
        result, after = {"subscription_id": record_id, "version": stored.get("version")}, (version + 1, stored["sig"])
        return subaddresses.store_beyond(
            account, record_id, after, said.email, orgs=said.orgs, named=said.named, result=result
        )
    raise PlatformError("hub_refused", hub_error="version_conflict")


def rename(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    if not label(args.name, LIMITS["name"]):
        raise PlatformError("invalid_argument", reason="label")

    def edit(body: dict[str, Any]) -> None:
        body["name"] = args.name

    return change(account, uuid_argument(args.id), edit)


def note(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    if args.clear == (args.note is not None) or (args.note is not None and not label(args.note, LIMITS["note"])):
        raise PlatformError("invalid_argument", reason="label")

    def edit(body: dict[str, Any]) -> None:
        body.pop("note", None)
        if args.note is not None:
            body["note"] = args.note

    return change(account, uuid_argument(args.id), edit)


def logout(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    def edit(body: dict[str, Any]) -> None:
        for name in ("token", "refresh_token", "relogin"):  # nothing left to renew (ADR-092 section 2)
            body.pop(name, None)

    revoke_at = [REVOKE_AT]
    fallback: dict[str, str] = {}

    def program_edit(body: dict[str, Any]) -> None:
        """Only the owner's words, the use and the account's address stay, with why there is no token (`logged_out`);
        the answer names why that address is the stored one (`subaddresses.address_fallback`)."""
        kept = {name: body[name] for name in KEPT if name in body}
        email = subaddresses.program_address(body)
        fallback.clear()  # a second attempt opens a newer version
        fallback.update(subaddresses.fallback_field(subaddresses.address_fallback(body)))
        body.clear()
        body.update(kept, relogin="logged_out")
        if email is not None:
            body["email"] = email
        revoke_at[0] = PROGRAM_REVOKE_AT

    try:
        result = change(account, uuid_argument(args.id), edit, program_edit=program_edit, ends=True)
    except PlatformError as error:
        # the logout is stored when only addresses are due: where its login is revoked is said all the same
        subaddresses.add_stored(error, status="not_logged_in", revoke_at=revoke_at[0], **fallback)
        raise
    return {**result, "status": "not_logged_in", "revoke_at": revoke_at[0], **fallback}


def use(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    orgs = sorted({uuid_argument(org) for org in args.org or []})
    if args.measure == bool(args.pool or orgs or args.own) or len(orgs) > MAX_ORGS:
        raise PlatformError("invalid_argument", reason="use")
    _only_organizations(account, orgs)
    wanted: dict[str, Any] = {"pool": bool(args.pool), "orgs": orgs}

    def edit(body: dict[str, Any]) -> None:
        # nobody loses the own sessions unasked: without `--own` and `--no-own` they stay as they are
        wanted["orgs"] = _beside_own(account, body, orgs, own=False if args.measure else args.own)
        # the empty use is sealed as well: a runner reads a record without any as one that serves its owner
        body["use"] = dict(wanted)

    result = change(account, uuid_argument(args.id), edit, released=True)
    return {**result, "use": shown_use(account, wanted)}


def _resign(account: Account, record_id: str, resigner: Resigner) -> bool:
    """Re-sign one further subscription a replaced agent of the user wrote last (module docstring, `resign_replaced`):
    False when it verifies as it is (nothing written), `PlatformError` when it does not open that way."""
    answer = fetch(account, record_id)
    if answer is None:
        raise PlatformError("not_found")
    try:
        open_own(account, record_id, answer, account.cred_keys(), kind=sublist.kind_of(answer))
    except Unverifiable as error:
        if error.code != "author_not_writer":
            raise unverified(error.code) from None
    else:
        return False
    change(account, record_id, _unchanged, resigner)
    return True


def _unchanged(_body: dict[str, Any]) -> None:
    """The edit of a record that is only sealed again."""


def resign_replaced(account: Account, resigner: Resigner) -> int:
    """After a rotation of `CK` (`credkey`): every further subscription whose newest version an agent of `resigner`
    wrote is sealed again by the actor (ADR-082 section 9.14); the count. A record that does not open that way or is
    gone is left as it is (`resign.left`); a refusal of the hub fails the step, which runs again - raised once every
    other record was tried."""
    done = 0
    failure: PlatformError | None = None
    for meta in listed(account):
        if meta["primary"]:
            continue  # re-signed by the rotation itself
        try:
            done += _resign(account, meta["id"], resigner)
        except PlatformError as error:
            if not left(error):
                failure = failure or error
            elif resign.named(error):  # it stays signed by the replaced agent
                refusals.refuse("subscriptions_rewrap", error, subscription_id=meta["id"])
    if failure is not None:
        raise failure
    return done


def remove(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    record_id = uuid_argument(args.id)
    # which provider's site ends the login: the hub names the kind it removed (also of a record it does not show while
    # `multi_agent` is off); an older hub names none, so the record is asked before; the own login of
    # the second provider is not removed at such a hub (`sublist.discard`)
    answer = fetch(account, record_id)
    asked = None if answer is None else sublist.named_kind(answer)
    by_kind = answer is not None and sublist.BY_KIND in answer
    kind = sublist.discard(account, record_id, by_kind=by_kind, known=answer is not None) or asked
    removed = {"subscription_id": record_id, "status": "removed"}
    # nobody knows the provider of a record that was gone before or whose kind is not known here: no page is named
    # rather than the wrong one
    return removed if kind not in REVOKE_PAGES else {**removed, "revoke_at": REVOKE_PAGES[str(kind)]}


def _list(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    found = overview(account, needs=True)
    if "summary_code" in found:
        # the figures of an older hub failed just now: the list is not lost with them, nor waits for them once more
        return {**found, "summary": None, "summary_counts": SUMMARY_COUNTS}
    # the line of every category of the page and the line "Action needed", from the hub (`subscriptions summary` has
    # every figure), every subscription named as the list names it
    titles = {
        str(item["id"]): subsummary.naming_of(item)
        for group in found["shared"]
        for item in group["subscriptions"]
        if isinstance(item.get("title"), str)
    }
    lines = subsummary.summary_lines(account, found["subscriptions"], titles)
    return {**found, "summary": lines, "summary_counts": SUMMARY_COUNTS}


# --- who used how much (ADR-103) ---


def foreign(shown: dict[str, Any]) -> dict[str, Any]:
    """`shown` of another owner's record (`subscription_id`, `owner_id`, `primary`): a further one - the user's sessions
    may use it only as one of `shared`, also when `list` does not hold it (no longer shared) - never names its owner (no
    `owner_id`, ADR-703; its `title` is its address); another person's primary record keeps its `owner_id` (ADR-103
    section 3)."""
    if shown["primary"]:
        return shown
    return {key: value for key, value in shown.items() if key != "owner_id"}


class OwnNames:
    """The user's own records as `list` names them, opened once and only when an own record is named."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.found: dict[str, dict[str, Any]] | None = None
        self.owners: dict[str, str | None] = {}
        self.addresses: dict[str, object] = {}
        """The hub's `address` of each subscription of another owner the list holds, by its ID."""
        self.opener = subaddresses.Opener(account)

    def get(self, record_id: str) -> dict[str, Any]:
        if self.found is None:
            listed = overview(self.account, named=False, addresses=self.addresses)
            self.found = {item["id"]: item for item in listed["subscriptions"]}
            # the owners of the subscriptions of other owners the user's sessions may use, as the hub names them
            self.owners = {
                str(item["id"]): item.get("owner_id") for group in listed["shared"] for item in group["subscriptions"]
            }
        return self.found.get(record_id, {})

    def title(self, record_id: str) -> dict[str, Any]:
        """The one name of the subscription `record_id` (owner order of 2026-12-23): an own one's address as `list`
        opens it, one of another owner the user's sessions may use by the address sealed for the members, one the list
        does not hold by its ID - never an owner's name."""
        own = self.get(record_id)
        if own:
            return subaddresses.own_title({"id": record_id, **own})
        if record_id not in self.owners:
            return subaddresses.title(record_id, None)
        return subaddresses.named(self.opener, record_id, self.addresses.get(record_id))

    def addressed(self, record_id: str, row: dict[str, Any]) -> dict[str, Any]:
        """The `title` of a row of an organization's answer that carries the record's `address`: one the user's list
        does not hold is named by that address."""
        if self.get(record_id) or record_id in self.owners or "address" not in row:
            return self.title(record_id)
        return subaddresses.named(self.opener, record_id, row["address"])

    def named(self, entry: dict[str, Any]) -> dict[str, Any]:
        """`entry` (a record's `subscription_id`, `owner_id` and `primary`) with `own`, the `name` the user may read and
        its `title` (owner order of 2026-12-23: its address, else its ID, `agent_platform.subaddresses`): an own
        record's name as `list` shows it (one that does not verify with its `status` and `code`), another owner's record
        by the address the hub returns with the entry (else with its row of the list; `foreign`), never by its owner's
        name. Whether it is the user's own is what the hub says (`own` of `subscriptions usage`): `owner_id` is the
        owner at the use, also after the user gave the subscription away. An entry without `own` (a session's) is the
        user's own when the user held it at the use and still holds it: the list holds it, or it is `primary`, which the
        hub says only while that owner holds it. One given away or removed since is named like every other shared one,
        by the address it carries."""
        said = entry.get("own")
        own = said if isinstance(said, bool) else entry["owner_id"] == self.account.user_id
        found = self.get(entry["subscription_id"]) if own else {}
        if not isinstance(said, bool) and not found and not entry["primary"]:
            own = False
        # the sealed address is opened below, never shown
        shown = {
            **{key: value for key, value in entry.items() if key != "address"},
            "own": own,
            "name": found.get("name"),
        }
        if found.get("status") == "unverifiable":
            shown.update({key: found[key] for key in ("status", "code") if key in found})
        elif own:
            # the address of its account (null: nobody names it) and what the page shows for it (`email_text`)
            shown.update(email=found.get("email"), email_text=email_text(found))
        if own:
            if found:
                return {**shown, **subaddresses.own_title({"id": entry["subscription_id"], **found})}
            title = self.carried(entry) if "address" in entry else self.title(str(entry["subscription_id"]))
            return {**shown, **title}
        if "address" not in entry:
            # an older hub's answer without the address of its rows: the row of the list names it
            return {**foreign(shown), **self.title(str(entry["subscription_id"]))}
        return {**foreign(shown), **self.carried(entry)}

    def carried(self, entry: dict[str, Any]) -> dict[str, Any]:
        """The title by the address the hub returned with `entry`, else its ID."""
        return subaddresses.named(self.opener, str(entry["subscription_id"]), entry["address"])


TITLE_DETAIL = "{title} ({detail})"
"""The one name of a subscription with its second line, as the page writes it in running text
(`subscriptions.title.detail`)."""


def email_text(found: dict[str, Any]) -> str | None:
    """The address of an own record as the page shows it (`emailText`/`shownEmail` of the web): the address of its
    account, None for a record from before whose account nobody names (it needs a login), one that does not verify and
    one the tool does not know. No placeholder: "e-mail unknown" beside an expired login read as a lost account
    (owner's instruction of 2026-12-16), and an address is never taken from another record."""
    if not found or found.get("status") == "unverifiable":
        return None
    email = found.get("email")
    return email if isinstance(email, str) else None


SERVED_TEXTS = ("subscription_id", "owner_id", "first_at", "last_at")
FIGURES = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "tokens")


def is_count(value: object) -> bool:
    """`value` is a JSON count: an integer (not a boolean) of 0 or more (also `telegrambot.hub_state`)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _figures_valid(item: dict[str, Any]) -> bool:
    """The requests and token counts of a row: non-negative integers; its times in the API form."""
    return all(is_count(item.get(name)) for name in FIGURES) and all(
        isinstance(item.get(name), str) and TIME_RE.fullmatch(item[name]) for name in ("first_at", "last_at")
    )


def _served_entry_valid(item: object) -> bool:
    share = item.get("token_share") if isinstance(item, dict) else None
    return (
        isinstance(item, dict)
        and all(isinstance(item.get(k), str) for k in SERVED_TEXTS)
        and isinstance(item.get("primary"), bool)
        and isinstance(item.get("provider", FIRST_PROVIDER), str)
        and _figures_valid(item)
        and isinstance(share, (int, float))
        and not isinstance(share, bool)
        and 0 <= share <= 1
    )


def _served_valid(block: dict[str, Any]) -> bool:
    """`subscriptions` of a session as `contracts/api/objects.json` `session_subscriptions` describes it."""
    current, entries = block.get("current"), block.get("served")
    return (
        isinstance(entries, list)
        and all(_served_entry_valid(item) for item in entries)
        and (current is None or (isinstance(current, dict) and isinstance(current.get("subscription_id"), str)))
        and (current is None or isinstance(current.get("owner_id"), str))
        and (current is None or isinstance(current.get("primary"), bool))
        and (current is None or isinstance(current.get("provider", FIRST_PROVIDER), str))
        and (block.get("access") is None or isinstance(block.get("access"), str))
        and is_count(block.get("unattributed_tokens"))
    )


def _record_and_owner(entry: dict[str, Any]) -> tuple[str, str]:
    return str(entry["subscription_id"]), str(entry["owner_id"])


def session_served(block: object, names: OwnNames) -> dict[str, Any] | None:
    """The hub's `subscriptions` of a session (ADR-103 section 5) as the tool shows it: every subscription that served
    it named (`OwnNames.named`), `now` the one in use now or `none` beside the session's `access` (an API key, the
    platform), and the tokens no subscription holds; each with its `provider`, null from a hub that names none. None
    from an older hub that sends none; a malformed one is `response_invalid`."""
    if block is None:
        return None
    if not isinstance(block, dict) or not _served_valid(block):
        raise unverified("response_invalid")
    current = block.get("current")
    # the one in use now is among the served ones, which carry its address (ADR-1892 section 6c); found by its owner as
    # well, since a record that was transferred during the session has one entry per owner
    carried = {_record_and_owner(item): item["address"] for item in block["served"] if "address" in item}
    if current is not None and "address" not in current and _record_and_owner(current) in carried:
        current = {**current, "address": carried[_record_and_owner(current)]}
    shown = {
        "access": block.get("access"),
        "now": "none" if current is None else names.named({"provider": None, **current}),
        "served": [names.named({"provider": None, **item}) for item in block["served"]],
        "unattributed_tokens": block.get("unattributed_tokens"),
    }
    if "decision" in block:
        # only `GET /v1/sessions/{session}` of a hub that decides the model access carries it (ADR-818 section 8)
        shown["decision"] = session_decision(block["decision"], names)
    return shown


CANDIDATE_TEXTS = ("provider", "subscription_id", "label", "reason", "measured_at", "until")
DECISION_FLAGS = ("applied", "most_free", "in_flight")
DECISION_SHOWN = ("seq", "trigger", "decided_at", "kind", "source", "wait", "reason", *DECISION_FLAGS)
DECISION_TEXTS = {
    "decision.chosen.most": (
        "Runs on {name} \N{EN DASH} {free}, other sessions counted: {sessions}. No other subscription it may use had"
        " more free quota."
    ),
    "decision.chosen.kept": (
        "Runs on {name} \N{EN DASH} {free}, other sessions counted: {sessions}. It keeps the subscription it runs on"
        " while that stays usable."
    ),
    "decision.chosen.flight": (
        "Runs on {name} \N{EN DASH} {free}, other sessions counted: {sessions}. Another subscription it may use had no"
        " less free quota, but more sessions."
    ),
    "decision.chosen.unread": "Runs on {name} \N{EN DASH} no figure of its quota.",
    "decision.chosen.waits.used_up": "The subscription it waits on, {name}, is used up.",
    "decision.chosen.waits.refuses_model": "The subscription it waits on, {name}, does not cover its model right now.",
    "decision.chosen.waits.other": "The subscription it waits on, {name}, cannot be used right now.",
    "decision.own.subscription": "Runs on the owner's own subscription.",
    "decision.own.api_key": "Runs on the owner's own API key.",
    "decision.platform": "Runs on DFX platform access.",
    "decision.waits.subscription": (
        "The owner's own subscription, which it waits on, is used up or does not cover its model right now."
    ),
    "decision.waits.platform": "DFX platform access, which it waits on, is used up.",
    "decision.none": "No model access: no subscription was eligible.",
    "decision.wait": "Waits for model quota until {at}.",
    "decision.wait.dfx": "Waits for model quota until {at}; DFX access could serve it with your consent.",
    "decision.unapplied": "The device of this session does not carry out the hub's choice yet.",
    "decision.unnamed": "a subscription of the organization",
}
"""The English sentences of the line "why a session runs on its model access", under the keys and with the texts of
the web client's catalog (`web/src/core/i18n/lazy/consumption.en.json`, `consumption.` before each key; its dash is
the en dash, named `EN DASH` here). The tool cannot read that catalog where it runs: the installed package ships no
file of `web/` (`pyproject.toml`, `tool.setuptools.package-data`). So the texts are kept here, and
`tests/platform/tool/test_session_decision_text.py` fails when one differs from the catalog. The page's further
sentences (`decision.others`, `decision.decided`) are not said here: the tool shows the candidates and `decided_at`
themselves; and it has no link (the page's is `shell.link.subscriptions`, the link the home screen has)."""
FREE_TEXT = "{p} free"
"""A share left as text, as the page writes it (`freeText`: `subscriptions.free` of `subscriptions.en.json`)."""
NO_ACCESS_TEXTS = {
    "model_access_unavailable": "No usable model access is configured for this task.",
    "model_quota_exhausted": "Every model access this session may use is used up for now.",
}
"""What a session without an access says, by the hub's reason: the `body` the web client's error catalog has for it
(`web/src/core/i18n/errors.en.json`; kept here and held equal by the same test, as `DECISION_TEXTS`). These two are
the reasons an order without an access names (`agent_hub.models.access` `UNAVAILABLE`, `QUOTA`); any other reason
says `decision.none`."""
WAITS_ON = ("used_up", "refuses_model")
"""The reasons a session waits on the subscription its order names that have a sentence of their own (`chosen.reason`,
the hub's reason of an excluded candidate; `WAITS_ON` of `SessionAccess.tsx`); any other one is
`decision.chosen.waits.other`."""
OWN_KINDS = ("subscription", "api_key")
"""The access kinds of the owner's own access with a sentence (`decision.own.<kind>`)."""
WAITED_KINDS = ("subscription", "platform")
"""The access kinds without a chosen subscription a session can wait on (`decision.waits.<kind>`): the hub orders a
wait only on an access with a release time - the owner's own subscription, which is used up or refused the
session's model for a time (`agent_hub.models.access.own_step`), or DFX access, which is used up; an API key never
is. The decision names no cause for an own access (it has no candidate), so the sentence of the own subscription
says both."""


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


CANDIDATE_SOURCES = ("own", "shared", "file")
"""The sources of a candidate (`session_access_candidate.source`): `own` is the session owner's own subscription,
which the hub lists without a name - excluded as refused or needing a login, or eligible when it competed with the
organization's subscriptions and lost (ADR-818 amendments 2026-12-16)."""


def _candidate_valid(item: object) -> bool:
    """One subscription of a decision as `contracts/api/objects.json` `session_access_candidate` describes it."""
    return (
        isinstance(item, dict)
        and item.get("source") in CANDIDATE_SOURCES
        and all(item.get(name) is None or isinstance(item.get(name), str) for name in CANDIDATE_TEXTS)
        and isinstance(item.get("eligible"), bool)
        and all(item.get(name) is None or _number(item.get(name)) for name in ("free_percent", "rank"))
        and is_count(item.get("placements"))
    )


def _decision_valid(found: dict[str, Any]) -> bool:
    """`subscriptions.decision` of a session as `contracts/api/objects.json` `session_access_decision` describes
    it."""
    chosen, candidates, wait = found.get("chosen"), found.get("candidates"), found.get("wait")
    return (
        isinstance(candidates, list)
        and all(_candidate_valid(item) for item in candidates)
        and (chosen is None or _candidate_valid(chosen))
        and all(isinstance(found.get(name), str) for name in ("trigger", "decided_at"))
        and all(found.get(name) is None or isinstance(found.get(name), str) for name in ("kind", "source", "reason"))
        and all(isinstance(found.get(name), bool) for name in DECISION_FLAGS)
        and is_count(found.get("seq"))
        and (wait is None or (isinstance(wait, dict) and isinstance(wait.get("until"), str)))
    )


def _candidate(item: dict[str, Any], names: OwnNames) -> dict[str, Any]:
    """A subscription of a decision as the tool shows it, named as `list` names it: every record by its
    address (`title`), an own one also by its `name`, a token file by its `label` and one the hub sent without a name by
    none; its figure as `subscriptions summary` writes it (`net_free`, with `net_free_percent` the hub's number) and its
    `provider` as the hub names it, null when it names none (an older hub, a record that is gone).
    `address_fallback` stands beside the title when that is the stored address of an undecodable token
    (`subaddresses.address_fallback`)."""
    record, free = item.get("subscription_id"), item.get("free_percent")
    own = {} if record is None else names.get(record)
    # the one name of a subscription (owner order of 2026-12-23): its address, else its ID
    naming: dict[str, Any] = {} if record is None else names.title(str(record))
    return {
        **{key: value for key, value in item.items() if key != "free_percent"},
        "provider": item.get("provider"),
        "own": bool(own),
        "name": own.get("name"),
        # an own record's address (null: none) and what the page shows for it (`email_text`): it or nothing
        "email": own.get("email") if email_text(own) is not None else None,
        "email_text": email_text(own),
        "label": item.get("label") if record is None else None,
        "title": naming.get("title"),
        **subaddresses.fallback_field(naming.get("address_fallback")),
        "net_free": None if free is None else subsummary.percent(free),
        "net_free_percent": free,
    }


def _said(key: str, **values: str) -> str:
    return DECISION_TEXTS[f"decision.{key}"].format(**values)


def access_text(found: dict[str, Any], chosen: dict[str, Any] | None) -> str:
    """The sentence of the ordered access, branch for branch as the session's page says it (`accessText` of
    `SessionAccess.tsx`). A session that waits does not run on the subscription its order names: the sentence says
    why it waits on it (`WAITS_ON`). One decided without a figure says so. Every other one names the free quota and the
    sessions the hub counted, and what of the two decided by the hub's statement: the sessions (`in_flight`), the quota
    (`most_free`), or neither - the session keeps its subscription. Without a chosen subscription the sentence is the
    one of the access kind (`_kind_text`). The chosen subscription is named as `list` names it (`_candidate`), one
    without a name as the page names it (`decision.unnamed`); a stored address of an undecodable token has its reason
    behind it (`subaddresses.fallback_mark`), which the page does not say."""
    if chosen is None:
        return _kind_text(found)
    # its address with its own name in brackets, as the page (`fullName`, owner order of 2026-12-23); a token file by
    # its label, one the hub sent without an ID as the page names it
    title = chosen.get("title") or chosen["label"] or _said("unnamed")
    name = (
        title
        if not chosen["name"] or chosen["name"] == title
        else TITLE_DETAIL.format(title=title, detail=chosen["name"])
    )
    name = subaddresses.fallback_mark(name, chosen.get("address_fallback"))
    if found["wait"] is not None:
        why = chosen["reason"] if chosen["reason"] in WAITS_ON else "other"
        return _said(f"chosen.waits.{why}", name=name)
    if chosen["net_free"] is None:
        return _said("chosen.unread", name=name)
    key = "flight" if found["in_flight"] else "most" if found["most_free"] else "kept"
    free, sessions = FREE_TEXT.format(p=chosen["net_free"]), str(chosen["placements"])
    return _said(f"chosen.{key}", name=name, free=free, sessions=sessions)


def _kind_text(found: dict[str, Any]) -> str:
    """`access_text` of an order that names no subscription of the organization: a session that waits on its
    owner's own subscription or on DFX access says why it waits on that access - the own subscription is used up
    or does not cover its model right now, DFX access is used up -, never that it runs on it (`WAITED_KINDS`); else
    the sentence of DFX access or of the owner's own access; and a session without an access says the error
    catalog's text for the hub's reason (`NO_ACCESS_TEXTS`), else `decision.none`."""
    kind = found["kind"]
    if found["wait"] is not None and kind in WAITED_KINDS:
        return _said(f"waits.{kind}")
    if kind == "platform":
        return _said("platform")
    if kind in OWN_KINDS:
        return _said(f"own.{kind}")
    return NO_ACCESS_TEXTS.get(found["reason"], _said("none"))


def decision_text(found: dict[str, Any], chosen: dict[str, Any] | None) -> str:
    """Why the session runs on its model access, in one line: the sentences of the line of the session's page in the
    web client (`SessionAccess.tsx`), word for word (`DECISION_TEXTS`) and in its order - the sentence of the ordered
    access (`access_text`, which alone adds the reason of a stored address), then the wait, with the choice of DFX
    access when the hub offers it, and, for an order no runner carries out (`applied` false), that the device does not
    carry out the hub's choice yet. The end of the wait is the hub's time as the tool writes times; the page writes it
    in the reader's time zone."""
    wait = found["wait"]
    lines = [access_text(found, chosen)]
    if wait is not None:
        lines.append(_said("wait.dfx" if wait.get("dfx_choice") is True else "wait", at=wait["until"]))
    if not found["applied"]:
        lines.append(_said("unapplied"))
    return " ".join(lines)


def session_decision(found: object, names: OwnNames) -> dict[str, Any] | None:
    """The hub's `subscriptions.decision` of a session (ADR-818 section 8) as the tool shows it: why the session runs
    on its model access - the ordered access, the chosen subscription and every other candidate named as `list`
    names them (`_candidate`), with the figure the decision was made with as `subscriptions summary` writes it, and
    `text`, the explanation in one line. Nothing is computed here: the figures, the rank, `most_free` and
    `in_flight` are the hub's. None for a session the hub never decided for; a malformed one is `response_invalid`."""
    if found is None:
        return None
    if not isinstance(found, dict) or not _decision_valid(found):
        raise unverified("response_invalid")
    chosen = None if found["chosen"] is None else _candidate(found["chosen"], names)
    return {
        **{key: found.get(key) for key in DECISION_SHOWN},
        "chosen": chosen,
        "candidates": [_candidate(item, names) for item in found["candidates"]],
        "text": decision_text(found, chosen),
    }


def _usage_entry(item: object) -> dict[str, Any]:
    texts = ("subscription_id", "owner_id", "since", "until")
    if (
        not isinstance(item, dict)
        or not all(isinstance(item.get(name), str) for name in texts)
        or not isinstance(item.get("own"), bool)
        or not isinstance(item.get("primary"), bool)
        or not isinstance(item.get("people"), list)
        or not all(isinstance(person, dict) and isinstance(person.get("user_id"), str) for person in item["people"])
        or not all(_by_session_valid(person.get("by_session", [])) for person in item["people"])
        or not (item.get("measured") is None or isinstance(item.get("measured"), dict))
        or not (item.get("total") is None or isinstance(item.get("total"), dict))
    ):
        raise unverified("response_invalid")
    return item


def _provided(person: dict[str, Any]) -> dict[str, Any]:
    """The `subscriptions` of a person of `usage`, each with its `provider` (null when the hub names none, an older
    one); empty for a person whose answer lists none."""
    uses = person.get("subscriptions")
    if not isinstance(uses, list):
        return {}
    return {"subscriptions": [{"provider": None, **use} if isinstance(use, dict) else use for use in uses]}


def _by_session_valid(rows: object) -> bool:
    """`by_session` of a person as `contracts/api/subscriptions-usage.response.json` `session_use` describes it."""
    return isinstance(rows, list) and all(
        isinstance(row, dict)
        and isinstance(row.get("session_id"), str)
        and (row.get("task_id") is None or isinstance(row.get("task_id"), str))
        and (row.get("wg_id") is None or isinstance(row.get("wg_id"), str))
        and (row.get("org_id") is None or isinstance(row.get("org_id"), str))
        and isinstance(row.get("readable"), bool)
        and _figures_valid(row)
        for row in rows
    )


class PeopleNames:
    """The member names of the people of `usage` (ADR-896 section 3, rule E-75): a person by the first organization of
    the user (by ID) whose verified names name them, None when none does; the names are read once, and only when a
    person is asked for (`_org_names`: an organization whose names cannot be read names nobody)."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.found: list[Names] | None = None

    def get(self, user: str) -> str | None:
        if self.found is None:
            orgs = sorted(str(item["org_id"]) for item in self.account.me().get("orgs", []))
            self.found = [names for org in orgs if (names := _org_names(self.account, org)) is not None]
        return next((names.members[user] for names in self.found if user in names.members), None)


def _titles(account: Account, entries: list[dict[str, Any]]) -> dict[str, str | None]:
    """The titles of the tasks of `by_session` rows the user reads (`readable` with its `wg_id`), opened and verified
    like `task list` (`sessions.metas`), one read per workgroup."""
    wgs = {
        row["wg_id"]
        for entry in entries
        for person in entry["people"]
        for row in person.get("by_session", [])
        if row["readable"] and row["wg_id"] is not None
    }
    found: dict[str, str | None] = {}
    for wg in sorted(wgs):
        found.update({task: title for task, (title, _owner) in metas(account, find_org(account, wg), wg).items()})
    return found


SESSIONS_NOTE = (
    "not listed for every subscription at once: name one with --subscription <subscription_id>, or use --session or"
    " --task"
)
"""Why `by_session` of a person is null (ADR-103 section 8)."""


USAGE_ROUTE = "/v1/me/subscriptions/usage"


def _known_or_none(ask: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
    """The answer of `ask`; None when the hub does not know a query parameter: it refuses one without a pointer
    (03-api.md section 1), a wrong value with it."""
    try:
        return ask()
    except PlatformError as error:
        if error.fields.get("hub_error") == "request_invalid" and not error.detail:
            return None
        raise


def _usage_answer(account: Account, query: dict[str, str]) -> dict[str, Any]:
    """The hub's answer. A chosen span is ordered and fetched (SUB-USAGE-ORDER): it can cover 92 days, more than one
    request may work on. An older hub is asked once more without what it does not know: one before SUB-USAGE-ORDER
    without `order`, one before SUB-USAGE-SESSIONS without `subscription`, whose entry is then taken from its full
    answer. The `people` of that one count every subscription, so they are left out: the entry names its own."""
    if query["period"] == "range":
        placed = {**query, "order": "new"}
        made = _known_or_none(lambda: subsummary.ordered(account, USAGE_ROUTE, placed, waiting="usage_waiting"))
        if made is not None:
            return made
    wanted = query.get("subscription")
    every = USAGE_ROUTE + "?" + urlencode({name: value for name, value in query.items() if name != "subscription"})
    if wanted is not None:
        one = USAGE_ROUTE + "?" + urlencode(query)
        made = _known_or_none(lambda: account.call("GET", one))
        if made is not None:
            return made
    answer: dict[str, Any] = account.call("GET", every)
    if wanted is None:
        return answer
    rows = [
        row
        for row in rows_of(answer, "subscriptions")
        if not isinstance(row, dict) or row.get("subscription_id") == wanted
    ]
    return {**answer, "subscriptions": rows, "people": [], "people_total": None}


def usage_overview(
    account: Account,
    period: str,
    since: str | None,
    until: str | None,
    *,
    session: str | None = None,
    task: str | None = None,
    subscription: str | None = None,
) -> dict[str, Any]:
    """`subscriptions usage` (module docstring): the hub's figures, each own subscription named as in `list` (one
    that does not verify with its `status`, `code` and `next` from `list`), and with `subscription`, `session` or
    `task` per person the sessions with the title of every task the user reads."""
    if period not in USAGE_PERIODS or (period != "range" and (since or until)) or (period == "range" and not since):
        raise PlatformError("invalid_argument", reason="period")
    query = {"period": period}
    for name, value in (("since", since), ("until", until)):
        if value is not None:
            if not TIME_RE.fullmatch(value):
                raise PlatformError("invalid_argument", reason=name)
            query[name] = value
    for name, value in (("session", session), ("task", task), ("subscription", subscription)):
        if value is not None:
            query[name] = uuid_argument(value)
    answer = _usage_answer(account, query)
    entries = [_usage_entry(item) for item in rows_of(answer, "subscriptions")]
    names = OwnNames(account)
    people_names = PeopleNames(account)
    titles = _titles(account, entries)
    found = []
    for entry in entries:
        named = names.get(entry["subscription_id"]) if entry["own"] else {}
        people = [
            {
                **person,
                "name": people_names.get(person["user_id"]),
                "you": person["user_id"] == account.user_id,
                # a task the user reads with the link of its page (`agent_platform.weblinks`), else null
                # null: the hub lists no sessions for this request (`SESSIONS_NOTE`)
                "by_session": None
                if "by_session" not in person
                else [
                    {
                        **row,
                        "title": titles.get(row["task_id"]) if row["readable"] else None,
                        "url": weblinks.task_url(account, row.get("org_id"), row.get("task_id"))
                        if row["readable"]
                        else None,
                    }
                    for row in person["by_session"]
                ],
            }
            for person in entry["people"]
        ]
        # null: an older hub names no provider, and its figures are of both programs' subscriptions, so none is guessed
        row: dict[str, Any] = {
            "provider": None,
            **{key: value for key, value in entry.items() if key != "address"},  # opened below, never shown
            "people": people,
        }
        row.update(name=named.get("name"), email=named.get("email"))
        if named.get("status") == "unverifiable":
            # a record that does not verify says so here too, with its code and repair (ADR-082 section 9.14)
            row.update({key: named[key] for key in ("status", "code", "next") if key in named})
        # every subscription by its address (owner order of 2026-12-23): an own one as `list`, one of another owner
        # by the address sealed for the members, never by its owner (`OwnNames.named`)
        title = subsummary.naming_of(names.named(entry))
        found.append({**(row if entry["own"] else foreign(row)), **title})
    # per person across subscriptions, the most consumed first (the owner's decision of 2026-12-11), as the hub sends it
    overall = [
        {
            **person,
            **_provided(person),
            "name": people_names.get(person["user_id"]),
            "you": person["user_id"] == account.user_id,
        }
        for person in answer.get("people") or []
        if isinstance(person, dict) and isinstance(person.get("user_id"), str)
    ]
    result: dict[str, Any] = {
        "period": period,
        "people": overall,
        "people_total": answer.get("people_total"),
        "subscriptions": found,
        "estimate": ESTIMATE_NOTE,
        "unit": UNIT_NOTE,
        "dfx_access": "agent-platform billing --org <org_id>",
    }
    if any("by_session" not in person for entry in entries for person in entry["people"]):
        result["by_session"] = SESSIONS_NOTE
    for name in ("since", "until"):
        if isinstance(answer.get(name), str):
            result[name] = answer[name]
    return result


def _usage(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return usage_overview(
        account,
        args.period,
        args.since,
        args.until,
        session=args.session,
        task=args.task,
        subscription=args.subscription,
    )


def _login_options(sub: Any) -> None:
    sub.add_argument("--automatic", action="store_true", help="sign in through the user's mailbox (no browser)")
    sub.add_argument(
        "--email",
        help="the account's e-mail address; with --automatic: the address to sign in with, "
        "when it is not the mailbox's",
    )
    sub.add_argument("--device", help="the platform device (default: an online one that can do it)")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the device (0-600)")
    sub.add_argument(
        "--vnc",
        action="store_true",
        help="when a check for humans waits, open its screen in your user's VNC viewer on this computer",
    )
    signinpage.options(sub)


def _mailbox_options(sub: Any) -> None:
    sub.add_argument("--mailbox-host", help="the subscription's own mailbox: IMAP host")
    sub.add_argument("--mailbox-port", type=int, help=f"IMAP port (default {IMAP_PORT})")
    sub.add_argument("--mailbox-user", help="IMAP user")
    sub.add_argument("--mailbox-email", help="the mailbox's own address")
    sub.add_argument("--mailbox-password-stdin", action="store_true", help="read the IMAP password from stdin")


def _register_usage(tree: Tree, group: Any) -> None:
    """`subscriptions usage` (ADR-103)."""
    sub = tree.command(
        group,
        "usage",
        _usage,
        "who used how much of which subscription: tokens, sessions and the estimated share of the quota per person,"
        " and with --subscription, --session or --task per person each session",
        example="agent-platform subscriptions usage --period week",
        words="verbrauch kollegen wer wieviel tokens guthaben anteil geschätzt fenster woche zeitraum person sitzung"
        " usage colleagues who how much tokens share estimated window week period person session",
        then="agent-platform subscriptions usage --period week --subscription <subscription_id>",
    )
    sub.add_argument("--period", default="five_hour", help="five_hour (default), week or range")
    sub.add_argument("--since", help="with --period range: start (2026-11-01T00:00:00.000Z)")
    sub.add_argument("--until", help="with --period range: end (default now)")
    sub.add_argument("--subscription", help="only this subscription, with every session of each person")
    sub.add_argument(
        "--session", help="only the use of this session (people: only the subscriptions each person is kept on)"
    )
    sub.add_argument(
        "--task", help="only the use of this task's sessions (people: only the subscriptions each person is kept on)"
    )


def _register_mailbox(tree: Tree, group: Any) -> None:
    """`subscriptions mailbox` (ADR-100 sections 1 and 7; `--from-kas`: `agent_platform.kas_mailbox`)."""
    sub = tree.command(
        group,
        "mailbox",
        mailbox,
        "set or remove the own mailbox of a subscription (password on stdin), or take it over from the KAS account",
        writes=True,
        example="printf '%s' \"$PASSWORD\" | agent-platform subscriptions mailbox --id <subscription_id> "
        "--mailbox-host imap.example.com --mailbox-user me --mailbox-email me@example.com --mailbox-password-stdin",
        words="postfach eigenes abo imap passwort kas all-inkl übernehmen mailbox own subscription password take over",
        then="agent-platform subscriptions mailbox --from-kas --all-missing --dry-run",
    )
    sub.add_argument("--id", help="the subscription (with --from-kas: instead of --all-missing)")
    _mailbox_options(sub)
    sub.add_argument("--clear", action="store_true", help="remove the own mailbox (the single mailbox is used again)")
    sub.add_argument("--check", action="store_true", help="let a platform device sign in to the own mailbox")
    sub.add_argument(
        "--from-kas",
        action="store_true",
        help="take the mailbox over from the stored KAS account: REPLACES the mail account's password at the provider",
    )
    sub.add_argument("--all-missing", action="store_true", help="with --from-kas: every subscription without one")
    sub.add_argument("--dry-run", action="store_true", help="with --from-kas: only list what would change")
    sub.add_argument(
        "--org",
        help="with --from-kas: the organization whose KAS login and subscriptions it takes (default: the only team "
        "organization you joined yourself; only on a hub with org_kas and org_subscriptions on)",
    )
    sub.add_argument("--device", help="the platform device of the check (default: an online one that can do it)")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the check (0-600)")


def register(tree: Tree) -> None:
    group = tree.group("subscriptions", "Claude and ChatGPT subscriptions logged in on a platform device")
    tree.command(
        group,
        "list",
        _list,
        "every subscription, Claude and ChatGPT, with its provider, status, use and the remaining quota, and how many"
        " per provider, own and per organization (never a token)",
        example="agent-platform subscriptions list",
        words="abos abonnements kontingent übersicht rest woche messen anbieter anzahl wie viele claude chatgpt gpt"
        " openai subscriptions quota overview remaining provider count how many",
    )
    _register_usage(tree, group)
    sub = tree.command(
        group,
        "add",
        add,
        "add a subscription of either provider: log it in on a platform device (link for the user's browser, or"
        " --automatic)",
        writes=True,
        example='agent-platform subscriptions add --name "Team"',
        words="abo hinzufügen anmelden zentral einloggen add subscription login central",
        then="agent-platform subscriptions login --request <request_id>",
    )
    sub.add_argument("--name", help="the label (up to 64 characters)")
    sub.add_argument("--note", help="what it is for (up to 500 characters)")
    sub.add_argument("--for-org", help="the organization that owns the new subscription (you are an admin of it)")
    sub.add_argument("--program", action="store_true", help="a ChatGPT subscription (default: Claude), same options")
    _login_options(sub)
    _mailbox_options(sub)
    sub.add_argument("--org", action="append", help="an organization whose sessions may use it (repeatable)")
    sub.add_argument("--register-name", help="a new account at the provider: the full name (registration)")
    sub.add_argument("--birth-date", help="a new account at the provider: the date of birth YYYY-MM-DD")
    sub.add_argument(
        "--consent",
        action="append",
        choices=list(CONSENTS),
        help="a consent the account holder gave for the new account (repeatable; only these boxes are ticked)",
    )
    sub = tree.command(
        group,
        "add-many",
        add_many,
        "add several subscriptions at once, each logged in side by side in its own sandbox with its own mailbox",
        writes=True,
        example="agent-platform subscriptions add-many --file subscriptions.json --wait 120",
        words="mehrere abos hinzufügen parallel registrieren postfach several subscriptions batch register mailbox",
        then="agent-platform subscriptions check --request <request_id>",
    )
    sub.add_argument(
        "--file",
        required=True,
        help="a JSON list of entries (name, note, email, mailbox, orgs, account, program); email is the address the "
        "login signs in with, the subscription carries the one the login names",
    )
    sub.add_argument("--device", help="the platform device (default: an online one that can do it)")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to follow the logins (0-600)")
    sub = tree.command(
        group,
        "check",
        check,
        "the state of one login; the picture of a check for humans and a person's click into it",
        writes=True,
        example="agent-platform subscriptions check --request <request_id> --out frame.jpg",
        words="prüfung mensch captcha bild klicken fortschritt human check picture click progress verify",
        then="agent-platform subscriptions check --request <request_id> --click 0.31,0.52",
    )
    sub.add_argument("--request", required=True, help="request_id of the login")
    sub.add_argument("--out", help="write the newest picture of the check for humans to this JPEG file")
    sub.add_argument(
        "--click",
        help="X,Y: a person's click into the picture (fractions of width and height); an agent's is answered, never "
        "carried out",
    )
    sub.add_argument("--relay", action="store_true", help="give the automation up: continue with link and code")
    sub.add_argument("--wait", type=int, default=10, help="seconds to wait for the next picture after a click")
    sub.add_argument("--org", help="the login of a subscription of this organization (ADR-1892, its admins)")
    _register_mailbox(tree, group)
    sub = tree.command(
        group,
        "login",
        login,
        "log a subscription of either provider in again on a platform device (name, note, mailbox and use stay), or"
        " follow a login that runs (--request)",
        writes=True,
        example="agent-platform subscriptions login --id <subscription_id>",
        words="erneut anmelden jetzt anmelden nicht angemeldet relogin log in again code folgen",
        then="agent-platform subscriptions login --request <request_id>",
    )
    sub.add_argument("--id", help="the subscription to log in")
    sub.add_argument("--request", help="request_id of a login that runs: follow it until it is done")
    sub.add_argument("--code", action="store_true", help="with --request: send the code the page shows (on stdin)")
    _login_options(sub)
    sub = tree.command(
        group,
        "rename",
        rename,
        "change the label of a subscription",
        writes=True,
        example='agent-platform subscriptions rename --id <subscription_id> --name "Review"',
        words="umbenennen bezeichnung name label rename",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--name", required=True)
    sub = tree.command(
        group,
        "note",
        note,
        "set or clear the note of a subscription",
        writes=True,
        example='agent-platform subscriptions note --id <subscription_id> --note "..."',
        words="notiz bemerkung wofür note remark",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--note")
    sub.add_argument("--clear", action="store_true")
    sub = tree.command(
        group,
        "logout",
        logout,
        "log a subscription out (the token is removed; name, note and use stay)",
        writes=True,
        example="agent-platform subscriptions logout --id <subscription_id>",
        words="abmelden ausloggen widerrufen logout sign out revoke",
    )
    sub.add_argument("--id", required=True)
    sub = tree.command(
        group,
        "use",
        use,
        "which sessions may use a subscription: --measure (only measured), your own, the shared pool of DFX or"
        " organizations",
        writes=True,
        example="agent-platform subscriptions use --id <subscription_id> --org <org_id>",
        words="verwendung freigeben nutzen messen eigene organisation pool use share measure own organization",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--measure", action="store_true", help="only measure it (the default of a new subscription)")
    sub.add_argument(
        "--own",
        action=argparse.BooleanOptionalAction,
        help="your own sessions, in every organization (without it they stay as they are)",
    )
    sub.add_argument("--pool", action="store_true", help="the shared pool of DFX (platform role `operator` only)")
    sub.add_argument("--org", action="append", help="an organization whose sessions may use it (repeatable)")
    sub = tree.command(
        group,
        "remove",
        remove,
        "remove a subscription and its readings",
        writes=True,
        example="agent-platform subscriptions remove --id <subscription_id>",
        words="abo entfernen löschen remove delete subscription",
    )
    sub.add_argument("--id", required=True)
    from agent_platform import orgsubs  # noqa: PLC0415 - orgsubs builds on this module

    orgsubs.register(tree, group)
