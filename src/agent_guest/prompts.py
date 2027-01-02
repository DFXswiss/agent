"""Prompt origin: registry of platform prompts and the UserPromptSubmit check (05-runner.md section 5.4, 4.6 no. 7).

A prompt the runner registered through ``POST /v1/sessions/{id}/prompts`` (``control_routes/prompts.py``) is
accepted once, in its own session, with its verified author. Text typed straight into the session's pane is allowed
(KONZEPT E-52: the ban of §6 Punkt 7 is removed): it is accepted as a turn of no platform prompt - a fresh
``prompt_id`` that names no prompt; the runner names the one person attached to write as the turn's acting user, for
the audit only, and the turn acts as the agent of its task like every turn (``agent_runner.credentials.acting``,
KONZEPT E-72, ADR-636). Only while the guest itself writes a registered prompt into that pane
(``delivering``, ``agent_guest.delivery``) is other text refused, so a delivery mixed with text the TUI put back
never runs and is typed again; and the text of a prompt whose delivery was just refused is refused too
(``agent_guest.delivery.withdrawn``), so a late hook never runs that failed prompt as typed text.

* ``normalise(text)`` - Claude Code's escaping of wrapper tags inside a prompt (``<\\pasted_content``,
  ``<\\/pasted_content``, seen with 2.1.330 before the UserPromptSubmit hook, ATS-02) undone; then, if the whole prompt
  (or the prompt without surrounding whitespace) is one ``<pasted_content id="...">`` wrapper of the TUI, its inner
  text; then surrounding whitespace removed; then NFC. Registered and submitted text go through the same steps, so a
  prompt whose text contains such a tag is accepted as registered and a forged wrapper hides nothing new
* ``prompt_sha256(text)`` - hex SHA-256 of the UTF-8 bytes of ``normalise(text)``; ``prompt_digest(journal,
  session_id, text)`` - the digest registration and check use: HMAC-SHA256 under the session's journal key when it has
  one (``journalseal``, ADR-776 section 4), else ``prompt_sha256``; the sender line is stored sealed under that key
* ``PromptRegistry(journal, state)`` (control process, owner of ``prompt_registry``):

  - ``register(session_id, prompt_id, text, speaker=None)`` - stores the hash for an active session (``not_found`` /
    ``state_conflict``) with the sender line the runner composed (``speaker``, ADR-083 section 1; checked by the
    request schema). Repeating the same ``prompt_id`` with the same text is accepted (runner retry); the same
    ``prompt_id`` with another text is ``id_conflict``, an already accepted ``prompt_id`` ``state_conflict``. Rows are
    keyed by ``prompt_id`` and never replaced, so the same text may be registered under several IDs (a repeated
    prompt); each registration is accepted once, the oldest unused one first.
  - ``decide(session_id, prompt)`` -> ``(accepted, speaker)`` - in one transaction: an unused row with the hash ->
    mark it used, journal ``session.hook`` (allow) and ``session.state prompt_accepted {prompt_id}``, set the session
    state ``working``, and return the sender line of exactly that row (``None`` when it has none); no such row and
    ``delivering`` false: the typed text is accepted the same way under a fresh UUIDv7 as ``prompt_id`` and without a
    sender line; otherwise (a delivery of the guest in progress, or ``prompt`` ``None`` for an unreadable hook body)
    journal ``session.hook`` (block) and ``session.state prompt_refused {prompt_id, reason: "unregistered"}`` with a
    fresh UUIDv7 as ``prompt_id`` (the refused text has no platform ID). The runner turns ``prompt_refused`` into the
    audit row ``session.prompt_refused``. ``check`` is the decision alone. With ``answer_by`` a decision taken after
    that time (``time.monotonic``) is the refusal (HOT-51 stage 2: the API process already answered ``block``).

* The turn a continuation answers (guest change ``WORK-THROUGH-HANDOVER``, #2335): a start of a main session may name
  ``accepted_turns``, the runner's count of the session's accepted prompts (``started``: the count of the session from
  then on, kept when the guest's own is larger), and every acceptance counts one more. A registration with ``turn``
  (the hub's continuation of an early stop) is taken only while that count is ``turn`` (else ``state_conflict``) and
  holds it with the row (``guest_meta`` ``turn_hold:<session>:<prompt>``). A held row is accepted only while the count
  is still that turn. The acceptance of every other prompt of the session withdraws, in its own transaction, each held
  row whose turn is no longer the count and journals ``prompt_refused {prompt_id, reason: "unregistered"}`` with its
  own ``prompt_id`` (``_superseded``, Review 2 of #2335 finding 2): a superseded continuation never waits unused in the
  registry, so the working session's next tool answer names no waiting instruction (``agent_guest.waiting``). A held
  row whose count moved otherwise (a later start raised it, ``started``) is withdrawn the same way when it is
  submitted, also before ``agent_guest.delivery`` types it (``withdraw_stale``). So it never runs after a newer turn
  and never waits behind it; the runner's continuation is then ``held``. Only a row still unused is refused so: a hold
  whose row the delivery already refused (``delivery_failed``) or withdrew for a resume is dropped silently, so no
  prompt is refused twice or refused after a withdrawal without one (Review 1 of #2335 at 69f0b7e, finding 2). A
  session without a count (started by an older runner) takes no registration with ``turn``. A registration with
  ``turn`` and ``again`` (the runner's registration again of a continuation it already handed, never a new hand-over)
  creates nothing: it is taken only while the unused row of exactly that prompt still holds that turn at the
  session's count, and queued for delivery again as after a restart of the control process, else ``state_conflict``
  (``again`` without ``turn`` is ``request_invalid``). So a registration again that crossed a refusal, a withdrawal or
  the acceptance never brings the continuation back, while a new hand-over of the same prompt after the runner settled
  it ``held`` is registered anew; no turn and no refusal outlive the row (Review 1 of #2335 at 820195a, finding 2),
  only the newest attempt (below). The runner marks
  a registration again only once the guest answered an earlier one with ``2xx``; before that it registers it without
  the mark, as at the hand-over: the same prompt and text of an unused row create nothing, and a used row or a moved
  count is ``state_conflict`` (Review 2 of #2335 at 4872965, finding 2). A registration may name ``attempt``, the
  runner's identity of that registration, also without ``turn`` (guest change ``COORDINATOR-ATTEMPT``, #4786): the
  row keeps the one of the newest registration it took (``guest_meta`` ``turn_attempt:<session>:<prompt>``), and the
  ``prompt_accepted`` and every ``prompt_refused`` of that row name it, so the runner tells the refusal of an earlier
  registration from one of the row it created anew (Review 2 of #2335 at 25f020d, finding 3). The runner's attempts of
  one prompt ascend in the time of their UUIDv7 (``agent_runner.notices.delivery._attempt``), and the guest keeps the
  newest one it took beyond the row's removal, until the session is forgotten (``forget``): a registration whose
  attempt is older is ``state_conflict``, creates nothing and journals nothing (``_older``), so a first registration
  that reaches the guest only after a newer attempt was refused cannot create the row anew; the same and a newer
  attempt are taken as before, and a registration without one as before this check (Review 2 of #2335 at 217e299,
  point 2). It is no state of a refusal: a new hand-over of the prompt carries a newer attempt and is taken.

* Notices that share a turn (guest change ``NOTICES-ONE-TURN``, ADR-5761, ``agent_guest.bundles``): each keeps its own
  row. Before ``agent_guest.delivery`` types the common text it keeps the digest of that text with the IDs of its
  notices (``keep_bundle``, a list in ``guest_meta`` ``bundle:<session>``), so the submission is recognised also by a
  control process that started meanwhile; the piped programs' worker names the IDs itself (``members``). A kept text
  stays until each of its notices is settled: accepted, withdrawn, or typed again in another text (``_settle``). The
  delivery or the acceptance of another prompt ends nothing, so a late hook still finds its notices. ``decide`` accepts
  all of them in one transaction while none was settled since - each row used, counted and journaled
  ``prompt_accepted`` with its own ``prompt_id`` and attempt, in their order - and none of them otherwise. The answer
  carries their sender lines, each different one once with the numbers of its notices (``bundles.senders``). The
  notices of a refused common text stay registered, and ``agent_guest.delivery.requeue`` delivers those that wait in no
  queue again (``left_of``). A prompt is in one kept text at most, so there are never more of them than registrations
  that wait.

* A common text the guest wrote is known by the reference in its head line (``joined``, ``_issued``): a keyed digest of
  the session, the notices' IDs and the whole text, under a key the guest draws once and keeps in ``guest_meta``
  (``bundle_proof_key``), which only root reads and no prompt, journal record or answer carries. So the text proves by
  itself, also to a control process that started since and whatever its age, that the guest wrote it, and no ended text
  has to be stored. A submission with a valid reference is taken only for a kept text, never as typed text or for a
  waiting prompt of the same text, and is refused otherwise: no notice is attributed to a person, and a late hook runs
  no notice twice. Every other submission is what it would be without this, also one that begins like a common text:
  the form alone never refuses anybody (E-52). A single registered prompt that is an exact copy of a common text is
  kept the same way, as a text of one prompt, and accepted once the guest types it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from agent_guest import bundles, journalseal
from agent_guest.clock import iso_ms, uuid7
from agent_guest.journal import Journal
from agent_guest.policy import BLOCK_REASON
from agent_guest.state import INACTIVE_STATES, Session, State, StateError

MONOTONIC: Callable[[], float] = time.monotonic
"""The clock of ``answer_by`` (system-wide, the API process uses the same)."""
_PASTED_RE = re.compile(r'<pasted_content id="[^"]*">\n(.*)\n</pasted_content id="[^"]*">', re.DOTALL)


_ESCAPED = (("<\\/pasted_content", "</pasted_content"), ("<\\pasted_content", "<pasted_content"))
TURNS = "accepted_turns"
"""The field of ``POST /v1/sessions`` with the runner's count of the session's accepted prompts (module docstring)."""
TURN = "turn"
"""The field of ``POST /v1/sessions/{id}/prompts`` with the turn a continuation answers (module docstring)."""
AGAIN = "again"
"""The field of ``POST /v1/sessions/{id}/prompts`` that marks the runner's registration again of a continuation
(module docstring)."""
ATTEMPT = "attempt"
"""The field of ``POST /v1/sessions/{id}/prompts`` and of the ``prompt_accepted`` and ``prompt_refused`` records with
the runner's identity of a registration (module docstring)."""
SHARED = "shared"
"""The field of ``POST /v1/sessions/{id}/prompts`` that marks a notice which may share its turn (module docstring)."""
_TURNS_KEY = "turns:"
_HOLD_KEY = "turn_hold:"
_ATTEMPT_KEY = "turn_attempt:"
_BUNDLE_KEY = "bundle:"
_PROOF_KEY = "bundle_proof_key"


def _hold_key(session_id: str, prompt_id: str) -> str:
    return f"{_HOLD_KEY}{session_id}:{prompt_id}"


def _attempt_key(session_id: str, prompt_id: str) -> str:
    return f"{_ATTEMPT_KEY}{session_id}:{prompt_id}"


def attempt_of(db: sqlite3.Connection, session_id: str, prompt_id: str) -> str | None:
    """The runner's identity of the newest registration of the row ``prompt_id`` the guest took (module docstring),
    None when it named none."""
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (_attempt_key(session_id, prompt_id),)).fetchone()
    return None if row is None else str(row[0])


def _older(db: sqlite3.Connection, session_id: str, prompt_id: str, attempt: str | None) -> bool:
    """``attempt`` is older than the newest attempt of ``prompt_id`` the guest took (module docstring): one comparison
    of the 48 bits of time that open both UUIDv7s. None, or no attempt kept, is never older."""
    kept = attempt_of(db, session_id, prompt_id)
    return attempt is not None and kept is not None and _time_of(attempt) < _time_of(kept)


def _time_of(attempt: str) -> int:
    """The Unix milliseconds that open the UUIDv7 ``attempt``, the order of the runner's attempts."""
    return int(attempt.replace("-", "")[:12], 16)


def _keep_attempt(db: sqlite3.Connection, session_id: str, prompt_id: str, attempt: str | None) -> None:
    """The row ``prompt_id`` keeps the runner's identity of the registration it just took (module docstring); one that
    names none leaves the row without one."""
    if attempt is None:
        db.execute("DELETE FROM guest_meta WHERE key = ?", (_attempt_key(session_id, prompt_id),))
    else:
        db.execute(
            "INSERT OR REPLACE INTO guest_meta (key, value) VALUES (?, ?)",
            (_attempt_key(session_id, prompt_id), attempt),
        )


def _bind(db: sqlite3.Connection, session_id: str, prompt_id: str, turn: int | None, attempt: str | None) -> None:
    """The row ``prompt_id`` holds the turn and the attempt of the registration it just took; a registration that names
    neither changes nothing of what is kept (module docstring)."""
    if turn is not None:
        db.execute(
            "INSERT OR REPLACE INTO guest_meta (key, value) VALUES (?, ?)",
            (_hold_key(session_id, prompt_id), str(turn)),
        )
    if turn is not None or attempt is not None:
        _keep_attempt(db, session_id, prompt_id, attempt)


def prompt_record(
    state: str, prompt_id: str, at: str, attempt: str | None, reason: str | None = None
) -> dict[str, str]:
    """The ``session.state`` record ``prompt_accepted`` or ``prompt_refused`` (with ``reason``) of a row, naming the
    runner's identity of the registration it took when it holds one (module docstring)."""
    body = {"state": state, "prompt_id": prompt_id}
    if reason is not None:
        body["reason"] = reason
    if attempt is not None:
        body[ATTEMPT] = attempt
    body["at"] = at
    return body


def started(db: sqlite3.Connection, session_id: str, accepted: int) -> None:
    """The count of the session's accepted prompts from its start on (module docstring): ``accepted``, or the guest's
    own count when that is larger (the same VM: a runner that has not read every acceptance yet never lowers it)."""
    db.execute(
        "INSERT INTO guest_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value ="
        " CAST(MAX(CAST(guest_meta.value AS INTEGER), CAST(excluded.value AS INTEGER)) AS TEXT)",
        (_TURNS_KEY + session_id, str(accepted)),
    )


def _turns(db: sqlite3.Connection, session_id: str) -> int | None:
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (_TURNS_KEY + session_id,)).fetchone()
    return None if row is None else int(row[0])


def _stale(db: sqlite3.Connection, session_id: str, prompt_id: str) -> bool:
    """The row holds a turn (a registration with ``turn``) that is no longer the session's count."""
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (_hold_key(session_id, prompt_id),)).fetchone()
    return row is not None and int(row[0]) != _turns(db, session_id)


def holds_turn(db: sqlite3.Connection, session_id: str, prompt_id: str) -> bool:
    """The row ``prompt_id`` holds a turn: a continuation (a registration with ``turn``)."""
    row = db.execute("SELECT 1 FROM guest_meta WHERE key = ?", (_hold_key(session_id, prompt_id),)).fetchone()
    return row is not None


def _unused(
    db: sqlite3.Connection, session_id: str, digest: str, prompt_id: str | None
) -> tuple[str, str | None] | None:
    """The unused row a submission takes (``decide``): exactly the registration ``prompt_id`` when the guest names it,
    else the oldest one with the text's digest (the UserPromptSubmit hook, which knows only the text)."""
    if prompt_id is not None:
        row = db.execute(
            "SELECT prompt_id, speaker FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND sha256 = ?"
            " AND used_at IS NULL",
            (session_id, prompt_id, digest),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT prompt_id, speaker FROM prompt_registry WHERE session_id = ? AND sha256 = ? AND used_at IS NULL"
            " ORDER BY registered_at, rowid LIMIT 1",
            (session_id, digest),
        ).fetchone()
    return None if row is None else (str(row[0]), row[1])


def _kept(db: sqlite3.Connection, key: str) -> Any:
    """The JSON value ``guest_meta`` keeps under ``key``, None without one."""
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else json.loads(row[0])


def _keep(db: sqlite3.Connection, key: str, value: object) -> None:
    db.execute("INSERT OR REPLACE INTO guest_meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))


def _mac(key: str, session_id: str, *parts: str) -> str:
    """The keyed digest of ``parts`` for the session; each part with its length, so no two lists of parts agree."""
    digest = hmac.new(bytes.fromhex(key), digestmod=hashlib.sha256)
    for part in (session_id, *parts):
        data = part.encode("utf-8", "surrogatepass")
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def joined(journal: Journal, session_id: str, together: Sequence[tuple[str, str]]) -> str:
    """What the session gets for the notices ``(prompt_id, text)``: a single one as it is, several as the common text
    with the guest's reference (module docstring). The same notices give the same text."""
    texts = [text for _id, text in together]
    if len(texts) == 1:
        return texts[0]
    with journal.transaction() as db:
        key = _kept(db, _PROOF_KEY)
        if key is None:
            key = secrets.token_hex(32)
            _keep(db, _PROOF_KEY, key)
    of = _mac(key, session_id, *(prompt_id for prompt_id, _text in together))[: len(bundles.NO_OF)]
    return bundles.text(texts, of, _mac(key, session_id, normalise(bundles.text(texts, of)))[: len(bundles.NO_MAC)])


def _issued(db: sqlite3.Connection, session_id: str, text: str) -> bool:
    """Whether the normalised ``text`` is a common text the guest itself wrote for this session: its reference is the
    one only the guest's key makes (module docstring)."""
    found, key = bundles.referred(text), _kept(db, _PROOF_KEY)
    if found is None or key is None:
        return False
    return hmac.compare_digest(found[0], _mac(key, session_id, found[1])[: len(bundles.NO_MAC)])


def keep_bundle(journal: Journal, session_id: str, text: str, prompt_ids: Sequence[str]) -> None:
    """``text`` is about to be typed for ``prompt_ids``: the notices of a common text, or one prompt alone. The IDs are
    kept with the digest of a common text the guest wrote; every other text is named by its own row. An earlier common
    text ends only when it holds one of these prompts (``_settle``, module docstring)."""
    with journal.transaction() as db:
        _settle(db, session_id, prompt_ids)
        if _issued(db, session_id, normalise(text)):
            entry = {"sha256": prompt_digest(journal, session_id, text), "prompts": list(prompt_ids)}
            _keep(db, _BUNDLE_KEY + session_id, [*_bundles(db, session_id), entry])


def _bundles(db: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The common texts of the session the guest typed and that are not settled, the oldest first (module docstring):
    ``sha256``, ``prompts`` and, once one of its notices was settled without the others, ``ended``."""
    found: list[dict[str, Any]] | None = _kept(db, _BUNDLE_KEY + session_id)
    return found or []


def _settle(db: sqlite3.Connection, session_id: str, prompt_ids: Sequence[str]) -> None:
    """``prompt_ids`` are accepted, withdrawn or about to be typed again: every common text that holds one of them ends
    - no submission of it is accepted any more - and keeps only its other notices, so the refusal of a late submission
    still finds them (``left_of``). One without a notice left is forgotten (module docstring)."""
    before = _bundles(db, session_id)
    after = []
    for entry in before:
        left = [prompt_id for prompt_id in entry["prompts"] if prompt_id not in prompt_ids]
        if left:
            after.append(entry if len(left) == len(entry["prompts"]) else {**entry, "prompts": left, "ended": True})
    if after:
        if after != before:
            _keep(db, _BUNDLE_KEY + session_id, after)
    elif before:
        db.execute("DELETE FROM guest_meta WHERE key = ?", (_BUNDLE_KEY + session_id,))


def _common(db: sqlite3.Connection, session_id: str, digest: str) -> list[tuple[str, str | None]]:
    """The rows a submission of a common text takes (``_issued``): all of the newest kept one's with this digest that
    did not end, or none (module docstring)."""
    for entry in reversed(_bundles(db, session_id)):
        if entry["sha256"] == digest and not entry.get("ended"):
            return _all_unused(db, session_id, entry["prompts"])
    return []


def left_of(journal: Journal, session_id: str, text: str) -> list[tuple[str, str]]:
    """The notices ``(prompt_id, text)`` of the refused common text ``text`` that are still registered and unused, to be
    delivered again (module docstring). Their texts are read from ``text`` itself, which the guest's reference proves,
    and each is matched with its own row; empty for every other text."""
    submitted = normalise(text)
    with journal.transaction() as db:
        if not _issued(db, session_id, submitted):
            return []
        digest = prompt_digest(journal, session_id, text)
        entries = [entry for entry in _bundles(db, session_id) if entry["sha256"] == digest]
        texts = {prompt_digest(journal, session_id, notice): notice for notice in bundles.split(submitted)}
        left = []
        for prompt_id in (prompt_id for entry in entries for prompt_id in entry["prompts"]):
            row = db.execute(
                "SELECT sha256 FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND used_at IS NULL",
                (session_id, prompt_id),
            ).fetchone()
            if row is not None and row[0] in texts:
                left.append((prompt_id, texts[row[0]]))
        return left


def _all_unused(db: sqlite3.Connection, session_id: str, prompt_ids: Sequence[str]) -> list[tuple[str, str | None]]:
    """The rows of ``prompt_ids`` in that order while every one of them is unused, else none (module docstring)."""
    rows = [
        db.execute(
            "SELECT prompt_id, speaker FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND used_at IS NULL",
            (session_id, prompt_id),
        ).fetchone()
        for prompt_id in prompt_ids
    ]
    return [] if None in rows else [(str(row[0]), row[1]) for row in rows]


def waits(journal: Journal, session_id: str, prompt_id: str) -> bool:
    """The registration ``prompt_id`` is there and unused."""
    with journal.transaction() as db:
        return bool(_all_unused(db, session_id, [prompt_id]))


def withdraw(db: sqlite3.Connection, session_id: str, prompt_id: str) -> bool:
    """The unused row withdrawn and the turn it held dropped; True only when an unused row was removed. The one place
    every withdrawal goes through (``_superseded``, ``withdraw_stale``, the stale row of ``decide``, the refusal and
    ``drop``): a refusal is journaled only when this returned True, so a row that is
    already accepted or gone - its outcome journaled when it went - is never refused (again). Nothing of the row is
    kept but its newest attempt, which refuses only an older registration (``_older``): a registration again finds it
    gone (module docstring); a caller that journals the refusal reads the row's attempt (``attempt_of``). A common text
    that holds the notice is accepted no more, also when the notice is registered anew (``_settle``)."""
    removed = db.execute(
        "DELETE FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND used_at IS NULL",
        (session_id, prompt_id),
    ).rowcount
    if removed:
        _settle(db, session_id, [prompt_id])
    db.execute("DELETE FROM guest_meta WHERE key = ?", (_hold_key(session_id, prompt_id),))
    return removed > 0


def drop(journal: Journal, session_id: str, prompt_id: str) -> None:
    """A registered prompt whose session is suspended before the prompt's turn began (a credit or model pause
    interrupts and suspends it; ``agent_guest.delivery``, ``agent_guest.sessions``): its unused registration is
    withdrawn without a refusal, so the runner hands it over again with the resume (``agent_runner.prompts.deliver``: a
    ``typed`` row of a suspended session); a refusal would end the instruction for good. A continuation (a row that
    holds a turn) is no instruction a resume hands again, and its registration again finds no row (module docstring): it
    is refused ``delivery_failed`` instead, so the runner settles it ``held`` and the hub's next listing hands it over
    anew (Review 1 of #2335 at 820195a, finding 2)."""
    at = iso_ms(journal.clock.now())
    with journal.transaction() as db:
        held = holds_turn(db, session_id, prompt_id)
        attempt = attempt_of(db, session_id, prompt_id)  # named in its refusal (module docstring, #2335)
        if withdraw(db, session_id, prompt_id) and held:
            body = prompt_record("prompt_refused", prompt_id, at, attempt, "delivery_failed")
            journal.insert(db, "session.state", body, session_id)


def _still_held(db: sqlite3.Connection, session_id: str, prompt_id: str, digest: str, turn: int) -> bool:
    """A registration again (module docstring): the unused row of exactly ``prompt_id`` with that text is still there
    and holds ``turn``, which is still the session's count."""
    row = db.execute(
        "SELECT 1 FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND sha256 = ? AND used_at IS NULL",
        (session_id, prompt_id, digest),
    ).fetchone()
    held = db.execute("SELECT value FROM guest_meta WHERE key = ?", (_hold_key(session_id, prompt_id),)).fetchone()
    return row is not None and held is not None and int(held[0]) == turn == _turns(db, session_id)


def _counted(db: sqlite3.Connection, session_id: str, prompt_id: str) -> None:
    """One more accepted prompt of the session (when it has a count); the accepted row holds no turn any more, and its
    newest attempt stays until the session is forgotten (module docstring)."""
    db.execute(
        "UPDATE guest_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = ?",
        (_TURNS_KEY + session_id,),
    )
    db.execute("DELETE FROM guest_meta WHERE key = ?", (_hold_key(session_id, prompt_id),))


def _superseded(db: sqlite3.Connection, session_id: str) -> list[tuple[str, str | None]]:
    """The unused rows of the session whose held turn is no longer its count (module docstring), withdrawn: the
    ``prompt_id``s of the rows actually removed, each with the attempt it held (``attempt_of``), so only they are
    refused; a hold whose row is gone is dropped silently (``withdraw``). One range read of the primary key of
    ``guest_meta`` (the session's ``turn_hold:`` keys)."""
    prefix = _hold_key(session_id, "")
    held = db.execute(
        "SELECT key, value FROM guest_meta WHERE key >= ? AND key < ?", (prefix, prefix[:-1] + ";")
    ).fetchall()
    count = _turns(db, session_id)
    gone: list[tuple[str, str | None]] = []
    for key, value in held:
        prompt_id = str(key)[len(prefix) :]
        if int(value) == count:
            continue
        attempt = attempt_of(db, session_id, prompt_id)
        if withdraw(db, session_id, prompt_id):
            gone.append((prompt_id, attempt))
    return gone


def forget(db: sqlite3.Connection, session_id: str) -> None:
    """The session's count, the turns its rows hold, the newest attempt of each of its prompts and its common texts
    (its purge)."""
    db.execute(
        "DELETE FROM guest_meta WHERE key IN (?, ?) OR key LIKE ? OR key LIKE ?",
        (
            _TURNS_KEY + session_id,
            _BUNDLE_KEY + session_id,
            f"{_HOLD_KEY}{session_id}:%",
            f"{_ATTEMPT_KEY}{session_id}:%",
        ),
    )


def withdraw_stale(journal: Journal, session_id: str, prompt_id: str) -> bool:
    """Withdraw the unused row ``prompt_id`` when the turn it holds is no longer the session's count, journaled
    ``prompt_refused unregistered`` with its own ``prompt_id`` (module docstring); True when it was withdrawn. A stale
    hold whose row is already gone is dropped without a refusal (``withdraw``), and False."""
    with journal.transaction() as db:
        attempt = attempt_of(db, session_id, prompt_id)
        if not _stale(db, session_id, prompt_id) or not withdraw(db, session_id, prompt_id):
            return False
        at = iso_ms(journal.clock.now())
        body = prompt_record("prompt_refused", prompt_id, at, attempt, "unregistered")
        journal.insert(db, "session.state", body, session_id)
    return True


def normalise(text: str) -> str:
    for escaped, plain in _ESCAPED:
        text = text.replace(escaped, plain)
    found = _PASTED_RE.fullmatch(text) or _PASTED_RE.fullmatch(text.strip())
    inner = found.group(1) if found else text
    return unicodedata.normalize("NFC", inner.strip())


def prompt_sha256(text: str) -> str:
    return hashlib.sha256(normalise(text).encode("utf-8", "surrogatepass")).hexdigest()


def prompt_digest(journal: Journal, session_id: str, text: str) -> str:
    """The digest the registry keeps of a prompt of the session: keyed with the session's journal key when it has one
    (``journalseal.digest``, ADR-776 section 4), else ``prompt_sha256``."""
    sealer = journal.sealer
    return journalseal.digest(None if sealer is None else sealer.key(session_id), normalise(text))


class PromptRegistry:
    def __init__(self, journal: Journal, state: State) -> None:
        self.journal = journal
        self.state = state

    def _active(self, session_id: str) -> Session:
        session = self.state.session(session_id)
        if session is None:
            raise StateError("not_found")
        if session.state in INACTIVE_STATES:
            raise StateError("state_conflict")
        return session

    def register(
        self,
        session_id: str,
        prompt_id: str,
        text: str,
        speaker: str | None = None,
        turn: int | None = None,
        *,
        again: bool = False,
        attempt: str | None = None,
    ) -> None:
        """The registration (module docstring); ``again``: the runner's registration again of a continuation, which
        creates nothing and is taken only while its unused row still holds ``turn`` at the session's count.
        ``attempt``: the runner's identity of this registration, with or without ``turn``; the row keeps that of the
        newest registration it took, and an older one is ``state_conflict`` (``_older``)."""
        sealer = self.journal.sealer
        if sealer is not None and sealer.locked(session_id):
            raise StateError("not_found")  # its folder is locked: neither digest nor sender line is stored in clear
        digest = prompt_digest(self.journal, session_id, text)
        if speaker is not None and sealer is not None:
            speaker = sealer.column(session_id, journalseal.SPEAKER, speaker)
        with self.journal.transaction() as db:
            self._active(session_id)
            if _older(db, session_id, prompt_id, attempt):
                # an attempt older than the newest the prompt took: never creates or changes anything (`_older`)
                raise StateError("state_conflict")
            if again:
                if turn is None:
                    raise StateError("request_invalid")
                if not _still_held(db, session_id, prompt_id, digest, turn):
                    raise StateError("state_conflict")  # refused, withdrawn, accepted or passed: never brought back
                _keep_attempt(db, session_id, prompt_id, attempt)
                return
            if turn is not None and _turns(db, session_id) != turn:
                raise StateError("state_conflict")  # a newer turn was accepted, or the session has no count
            row = db.execute(
                "SELECT sha256, used_at FROM prompt_registry WHERE session_id = ? AND prompt_id = ?",
                (session_id, prompt_id),
            ).fetchone()
            if row is not None:
                if row[0] != digest:
                    raise StateError("id_conflict")
                if row[1] is not None:
                    raise StateError("state_conflict")
            else:
                db.execute(
                    "INSERT INTO prompt_registry (session_id, sha256, prompt_id, registered_at, used_at, speaker)"
                    " VALUES (?, ?, ?, ?, NULL, ?)",
                    (session_id, digest, prompt_id, iso_ms(self.journal.clock.now()), speaker),
                )
            _bind(db, session_id, prompt_id, turn, attempt)

    def check(self, session_id: str, prompt: str | None, *, delivering: bool = False) -> bool:
        return self.decide(session_id, prompt, delivering=delivering)[0]

    def decide(
        self,
        session_id: str,
        prompt: str | None,
        *,
        answer_by: float | None = None,
        delivering: bool = False,
        prompt_id: str | None = None,
        stage: Callable[[str | None], None] | None = None,
        members: Sequence[str] = (),
    ) -> tuple[bool, str | None]:
        """The decision on a submitted prompt (module docstring). ``prompt_id``: a registered prompt the guest itself
        submits (the piped programs' worker, ``agent_guest.sessions``) is taken only as exactly that unused row, never
        as typed text: a row that is gone - withdrawn, refused or accepted, its outcome journaled then - is not
        accepted and nothing more is journaled. ``members``: the same for the notices of a common text, all of them or
        none. ``stage`` gets the sender line of exactly the row that is accepted (None for typed text; the lines of all
        rows of a common text) inside the transaction, so what it keeps is there before the acceptance is."""
        now = self.journal.clock.now()
        at = iso_ms(now)
        with self.journal.transaction() as db:
            session = self._active(session_id)
            rows: list[tuple[str, str | None]] = []
            stale: str | None = None
            # past `answer_by` (taken under the journal's lock, so the waiting for it counts) Claude Code already saw
            # the closed `block`: the decision is the refusal, never an acceptance it did not see (HOT-51 stage 2)
            if prompt is not None and (answer_by is None or MONOTONIC() <= answer_by):
                rows, stale, common = self._rows(db, session_id, prompt, prompt_id, members)
                if not rows and (prompt_id is not None or members) and stale is None:
                    return False, None  # no typed turn: the worker's prompt is gone with its outcome journaled
                if not rows and not delivering and stale is None and not common:
                    rows = [(uuid7(now), None)]  # typed into the pane (E-52): a turn of no platform prompt
                if answer_by is not None and MONOTONIC() > answer_by:
                    rows = []  # checked again right before the acceptance is written: still in time, or refused
            if not rows:
                attempt: str | None = None
                if stale is not None:
                    attempt = attempt_of(db, session_id, stale)
                    withdraw(db, session_id, stale)  # read unused in this transaction: it is removed
                self.journal.insert(
                    db,
                    "session.hook",
                    {"event": "UserPromptSubmit", "decision": "block", "reason": BLOCK_REASON},
                    session_id,
                )
                refused = uuid7(now) if stale is None else stale
                body = prompt_record("prompt_refused", refused, at, attempt, "unregistered")
                self.journal.insert(db, "session.state", body, session_id)
                return False, None
            speaker = bundles.senders([self._opened(session_id, row[1]) for row in rows])
            if stage is not None:
                stage(speaker)
            self.journal.insert(db, "session.hook", {"event": "UserPromptSubmit", "decision": "allow"}, session_id)
            for accepted, _line in rows:
                db.execute(
                    "UPDATE prompt_registry SET used_at = ? WHERE session_id = ? AND prompt_id = ?",
                    (at, session_id, accepted),
                )
                taken = attempt_of(db, session_id, accepted)  # the registration of the row it accepted (docstring)
                _counted(db, session_id, accepted)
                body = prompt_record("prompt_accepted", accepted, at, taken)
                self.journal.insert(db, "session.state", body, session_id)
            _settle(db, session_id, [accepted for accepted, _line in rows])  # other common texts may still come
            for gone, held in _superseded(db, session_id):  # this acceptance began a newer turn (module docstring)
                body = prompt_record("prompt_refused", gone, at, held, "unregistered")
                self.journal.insert(db, "session.state", body, session_id)
            self.state.save_session(replace(session, state="working"), db)
            return True, speaker

    def _rows(
        self, db: sqlite3.Connection, session_id: str, prompt: str, prompt_id: str | None, members: Sequence[str]
    ) -> tuple[list[tuple[str, str | None]], str | None, bool]:
        """The unused rows a submission takes (``decide``): those of a common text, or the one of its text (module
        docstring); the row of its text that a newer turn overtook, which is not taken; and whether the text is a common
        one the guest wrote, which is never typed text."""
        if members:
            return _all_unused(db, session_id, members), None, True
        digest = prompt_digest(self.journal, session_id, prompt)
        if prompt_id is None and _issued(db, session_id, normalise(prompt)):
            return _common(db, session_id, digest), None, True
        row = _unused(db, session_id, digest, prompt_id)
        if row is None:
            return [], None, False
        return ([], row[0], False) if _stale(db, session_id, row[0]) else ([row], None, False)

    def _opened(self, session_id: str, speaker: str | None) -> str | None:
        """A stored sender line in clear (``journalseal``)."""
        sealer = self.journal.sealer
        if speaker is None or sealer is None:
            return speaker
        return sealer.opened(session_id, journalseal.SPEAKER, speaker)
