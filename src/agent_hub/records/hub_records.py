"""The closing and notice records (docs/platform/pull-request-records.md, "Closing and notice records"; migration
`20261223201000_pull_record_codes`): who writes them, their codes, and their switches; the owner's decision of
2026-12-23 ends their comments hard, without a comparison.

Switches (`level`, per kind): with `pull_records` or the switch of the kind (`KIND_SWITCHES`: `pull_records_closing`,
`pull_records_notice`) off nothing of the kind is written here, and its comments are as before (`OFF`). With both on
the hub stores each record of the kind and every comment is still posted (`STORE`). With `records_decide` on as well,
the record alone counts (`DECIDE`): the hub posts no closing comment and no session is asked for one
(`agent_hub.coordinator.machine.Facts.records_decide`), and the guard's notice asks a session for its notice record
instead of a comment (`agent_hub.notices.pull.text`). There is no comparison of record and comment for these kinds:
nothing reads either of them to decide; both are for the people of the workgroup and their agents.

Who writes which record, each in the transaction that writes what it records, one statement:

- `closing`, the hub (`closing`): the coordinator's step that orders the closing job of a head whose reviews are clean
  and whose checks passed (`agent_hub.coordinator.store.step`), codes `finished` and the runs carried over from an older
  head; once per pull request and head (`pull_record_closing_once`, `ON CONFLICT DO NOTHING`).
- `notice`, the hub (`notice`): every order of the guard of open pull requests (`agent_hub.openpulls.store`) - `told`,
  `started` and `gave_up`, with `review2_model` when the order names a model - and its count `waits_for_person` with the
  login of the label; one record per order, so the guard's own once-rules are the records' (`core_pull_order_once`). A
  pull request without a responsible task gets no record: a record belongs to a workgroup, and only the audit row counts
  it.
- `notice`, a session (`agent_hub.operations.notice_records`): its `github.update_issue` that closes the pull request
  or `github.update_pull_request` that sets `waits-for:<login>`, with the sealed parameter `notice`; codes `closed`,
  `waits_for` and the login.

Clear facts only: the codes of `lists`, a head, a login; the sealed half of a session's notice is the operation's sealed
parameters, which the hub never opens. A hub record has none. ADR-1191: each write is one `INSERT ... SELECT` by the key
of the pull request (`core_pull_repo_id_number_key`) and the task's primary key, never a GitHub call.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.features import PULL_RECORDS, PULL_RECORDS_CLOSING, PULL_RECORDS_NOTICE, RECORDS_DECIDE, Switches
from agent_hub.records import lists

OFF, STORE, DECIDE = "off", "store", "decide"
KIND_SWITCHES = {"closing": PULL_RECORDS_CLOSING, "notice": PULL_RECORDS_NOTICE}
"""The start of each kind of this module (`agent_hub.features`)."""
LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
"""A GitHub login, as the CHECK `pull_record_login`."""

INSERT: LiteralString = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, codes,"
    " login) SELECT %(id)s, p.org_id, t.wg_id, p.repo_id, p.number, %(kind)s, %(head)s, %(session)s, t.id, %(at)s,"
    " %(codes)s, %(login)s FROM hub.core_pull p JOIN hub.task t ON t.id = %(task)s AND t.org_id = p.org_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s ON CONFLICT DO NOTHING RETURNING id"
)
"""The record of a pull request the hub keeps and a task of its organization (key `core_pull_repo_id_number_key`, the
task's primary key): the organization is the pull request's, the workgroup the task's; nothing for a second closing of
the head (`pull_record_closing_once`) or for a pull request or task that does not fit."""
INSERT_BY_NAME: LiteralString = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, codes,"
    " login) SELECT %(id)s, p.org_id, t.wg_id, p.repo_id, p.number, 'closing', %(head)s, NULL, t.id, %(at)s,"
    " %(codes)s, NULL FROM hub.task t JOIN hub.core_repo r ON r.org_id = t.org_id AND r.full_name = lower(%(repo)s)"
    " AND r.unlisted_at IS NULL JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE t.id = %(task)s ON CONFLICT DO NOTHING RETURNING id"
)
"""The closing record of the coordinator, which names the pull request by `owner/name` (`core_repo_listed_name`, then
`core_pull_repo_id_number_key`; the task by its primary key)."""


def level(switches: Switches | None, kind: str) -> str:
    """`OFF`, `STORE` or `DECIDE` of `kind` (`closing` or `notice`; module docstring): `records_decide` acts only with
    `pull_records` and the switch of the kind, since a record that alone counts must be stored."""
    if switches is None or not switches.enabled(PULL_RECORDS) or not switches.enabled(KIND_SWITCHES[kind]):
        return OFF
    return DECIDE if switches.enabled(RECORDS_DECIDE) else STORE


def check(kind: str, *, session: bool, codes: Sequence[str], login: str | None) -> str | None:
    """The reason the codes and login of a record of `kind` given by a session (`session`) or the hub break the
    catalog, None when they fit: `kind` for a kind without codes, `giver` for a closing of a session, `codes` for codes
    outside the giver's list, repeated, too many or none (a closing starts with `finished`), `login` for a login that is
    missing beside `waits_for`, of the wrong form or beside no person-wait."""
    if kind not in lists.HUB_KINDS:
        return "kind"
    if kind == "closing" and session:
        return "giver"
    allowed = lists.CLOSING_CODES if kind == "closing" else lists.SESSION_NOTICE_CODES
    if kind == "notice" and not session:
        allowed = lists.HUB_NOTICE_CODES
    first = kind != "closing" or (bool(codes) and codes[0] == "finished")
    counted = 1 <= len(codes) <= lists.MAX_CODES and len(set(codes)) == len(codes)
    if not counted or not first or any(code not in allowed for code in codes):
        return "codes"
    waits = "waits_for" in codes or "waits_for_person" in codes
    formed = login is None or (waits and LOGIN_RE.fullmatch(login) is not None)
    return "login" if not formed or ("waits_for" in codes and login is None) else None


def _new_id(at: datetime) -> UUID:
    return UUID(uuid7(int(at.timestamp() * 1000)))


@dataclass(frozen=True)
class SessionNotice:
    """A session's notice record as check H3h accepted it (`agent_hub.operations.notice_records`), stored by `store`
    in the registration's transaction: the pull request by its row's key, the head the hub keeps, the codes and the
    login."""

    task: UUID
    repo: UUID
    number: int
    head: str
    session: UUID
    codes: tuple[str, ...]
    login: str | None
    at: datetime

    def store(self, connection: Any) -> UUID | None:
        """Store the record (`notice`); its ID, None when the pull request or task does not fit any more."""
        return notice(
            connection,
            task=self.task,
            repo=self.repo,
            number=self.number,
            head=self.head,
            codes=self.codes,
            at=self.at,
            session=self.session,
            login=self.login,
        )


def closing(
    connection: Any,
    *,
    task: UUID,
    repo: str,
    number: int,
    head: str,
    carried: tuple[str | None, str | None],
    at: datetime,
) -> UUID | None:
    """The hub's closing record of `head` (module docstring): `finished`, and `review1_carried`, `review2_carried` for
    a review carried over from an older head (`machine.Order.carried`); its ID, None when the head has one already or
    the hub keeps no such pull request. The caller writes it only from the level `STORE` on (`level`)."""
    codes = ["finished"]
    codes += [code for code, older in zip(("review1_carried", "review2_carried"), carried, strict=True) if older]
    row = connection.execute(
        INSERT_BY_NAME,
        {"id": _new_id(at), "head": head, "at": at, "codes": codes, "repo": repo, "number": number, "task": task},
    ).fetchone()
    return None if row is None else row[0]


def notice(
    connection: Any,
    *,
    task: UUID,
    repo: UUID,
    number: int,
    head: str,
    codes: Sequence[str],
    at: datetime,
    session: UUID | None = None,
    login: str | None = None,
) -> UUID | None:
    """A notice record of the hub (`session` None) or of a session (module docstring); its ID, None when the hub keeps
    no such pull request or the task is of another organization. `ValueError` for codes that break the catalog
    (`check`): every caller names codes of its own list."""
    reason = check("notice", session=session is not None, codes=codes, login=login)
    if reason is not None:
        raise ValueError(reason)
    row = connection.execute(
        INSERT,
        {
            "id": _new_id(at),
            "kind": "notice",
            "head": head,
            "session": session,
            "at": at,
            "codes": list(codes),
            "login": login,
            "task": task,
            "repo": repo,
            "number": number,
        },
    ).fetchone()
    return None if row is None else row[0]
