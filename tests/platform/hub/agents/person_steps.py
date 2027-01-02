"""The inventory of the steps of the hub that ask for the person: a confirmation, a passkey or an approval of the
person, and every place that tells the person's browser from an agent and refuses (KONZEPT E-107, ADR-4749 section 3).

An agent to which its person gave full access can do on the platform what its person can. A step that asks for a
gesture or a confirmation of the person is therefore either open to that agent - on the same route, or in a form of the
agent's own with the proof of its own key (ADR-4880) - or it is a defect that names the pull request that opens it. This
module holds both halves of that statement:

- `scan` reads the source of the hub and finds every such place, and `gate_routes` the routes the
  request gate keeps (`agents.scope.EXCEPTIONS` and `ORCHESTRATOR_EXCEPTIONS`).
- `PLACES` and `GATE` list every place and route found, each with what the person does there, its state and who opens
  it.

`tests/platform/test_person_steps.py` holds the two equal among the light checks of every pull request, so a step that
asks for the person can not be added without its row, and a row can not stay once its place is gone. The table of
`docs/platform/agent-parity-inventory/person-steps.md` is written from this module (`place_rows`, `gate_rows`).

A place is named by its file below `src/agent_hub/` and the function that holds it, never by a line, so a change beside
it moves nothing.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_hub.agents import scope
from agent_hub.errors import ERROR_STATUSES

ROOT = Path(__file__).resolve().parents[4]
HUB = ROOT / "src" / "agent_hub"

# --- what the scan finds ----------------------------------------------------------------------------------------------

PERSON_CODES: Mapping[str, str] = {
    "confirmation_required": "the step waits for the single-use confirmation of the person (ADR-1750 gap G1)",
    "pairing_gesture_required": "the browser session that confirms an agent was not made by a gesture for it",
}
"""The error codes that ask for the person."""
PERSON_REASONS: Mapping[str, str] = {
    "human_only": "the step is kept for the person, or for the person's own computer",
    "personal_agent_only": "the step is kept for the agent on a computer of the person",
    "release_approval_required": "the step waits for the approval of a release, which a passkey gives",
}
"""The reasons of a `403 forbidden` that ask for the person."""
PASSKEY_CALLS = frozenset(
    {
        # a WebAuthn ceremony is opened or used
        "create_ceremony",
        "insert_ceremony",
        "take_ceremony",
        # a gesture on the person's authenticator is verified
        "check_client_data",
        "check_sign_in_authenticator_data",
        "verify_passkey_signature",
        "verify_registration",
        "verify_assertion",
        "verify_webauthn",
        "verify_approval",
        # a browser session made by a gesture is required
        "gesture_session",
        "approval_session",
    }
)
"""The functions that open or verify a gesture of the person: a call of one is a place."""
CALLER_KINDS = frozenset({"agent", "session"})
"""The kinds of a signed caller: a condition on one of them that refuses is a place."""

WORDS = re.compile(r"human|person|passkey|gesture|confirm|approv|authenticator|browser|presence|verification|ceremony")
"""What the name of a code or reason that asks for the person would hold: every such name of the hub is judged, in
`PERSON_CODES`, `PERSON_REASONS` or `OTHER_NAMES`, so a new one is found by its name before it has a place."""
OTHER_NAMES: Mapping[str, str] = {
    "ceremony_invalid": "a ceremony that is unknown, used or expired: its caller starts a new one",
    "authenticator_data_invalid": "a malformed answer of an authenticator",
    "user_presence_missing": "a passkey answer without its gesture: judged inside the verification of a gesture",
    "user_verification_missing": "a passkey answer without its gesture: judged inside the verification of a gesture",
    "last_passkey": "the last passkey of an account stays, for the person and the agent alike",
    "confirmation_declined": "the person declined this request; the gate says so until the confirmation expires",
}
"""The names `WORDS` finds that ask for nothing: each with what it says."""


def _called(node: ast.Call) -> str | None:
    target = node.func
    if isinstance(target, ast.Name):
        return target.id
    return target.attr if isinstance(target, ast.Attribute) else None


def _reason(node: ast.Call) -> str | None:
    """The literal reason of the detail of a `HubError(...)`."""
    for keyword in node.keywords:
        if keyword.arg != "detail" or not isinstance(keyword.value, ast.Dict):
            continue
        for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "reason" and isinstance(value, ast.Constant):
                return str(value.value)
    return None


def _kinds(test: ast.expr) -> set[str]:
    """The kinds of a caller a condition compares a `.kind` with."""
    found: set[str] = set()
    for node in ast.walk(test):
        if not isinstance(node, ast.Compare) or not isinstance(node.left, ast.Attribute) or node.left.attr != "kind":
            continue
        for comparator in node.comparators:
            found |= {
                item.value
                for item in ast.walk(comparator)
                if isinstance(item, ast.Constant) and item.value in CALLER_KINDS
            }
    return found


class _Finder(ast.NodeVisitor):
    def __init__(self, file: str) -> None:
        self.file = file
        self.names: list[str] = []
        self.found: set[tuple[str, str]] = set()

    def _named(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        self.names.append(node.name)
        self.generic_visit(node)
        self.names.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._named(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._named(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._named(node)

    def _add(self, sign: str) -> None:
        self.found.add((f"{self.file}::{'.'.join(self.names) or '<module>'}", sign))

    def visit_Call(self, node: ast.Call) -> None:
        called = _called(node)
        if called == "HubError":
            code = str(node.args[0].value) if node.args and isinstance(node.args[0], ast.Constant) else None
            if code in PERSON_CODES:
                self._add(f"code {code}")
            reason = _reason(node)
            if reason in PERSON_REASONS:
                self._add(f"reason {reason}")
        elif called in PASSKEY_CALLS:
            self._add(f"passkey {called}")
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        kinds = _kinds(node.test)
        if kinds and any(isinstance(statement, ast.Raise) for statement in node.body):
            self._add(f"caller {'/'.join(sorted(kinds))}")
        self.generic_visit(node)


def scan(root: Path = HUB) -> frozenset[tuple[str, str]]:
    """`(place, sign)` of every place of the source below `root` that asks for the person: a refusal with a code of
    `PERSON_CODES` or a reason of `PERSON_REASONS`, a call of `PASSKEY_CALLS`, and a condition on the kind of the caller
    that refuses. A place is `<file>::<function>`."""
    found: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        finder = _Finder(path.relative_to(root).as_posix())
        finder.visit(ast.parse(path.read_text(encoding="utf-8")))
        found |= finder.found
    return frozenset(found)


def names(root: Path = HUB) -> frozenset[str]:
    """Every error code the hub declares and every literal reason of a refusal in its source."""
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and _called(node) == "HubError":
                if node.args and isinstance(node.args[0], ast.Constant):
                    found.add(str(node.args[0].value))
                reason = _reason(node)
                if reason is not None:
                    found.add(reason)
            elif isinstance(node, ast.Dict):
                found |= {
                    str(value.value)
                    for key, value in zip(node.keys, node.values, strict=True)
                    if isinstance(key, ast.Constant) and key.value == "reason" and isinstance(value, ast.Constant)
                }
    return frozenset(found | set(ERROR_STATUSES))


def gate_routes() -> frozenset[str]:
    """`METHOD /path` of every route the request gate keeps from an agent (`agents.scope`)."""
    return frozenset(f"{method} {path}" for method, path in (*scope.EXCEPTIONS, *scope.ORCHESTRATOR_EXCEPTIONS))


# --- the inventory ----------------------------------------------------------------------------------------------------

State = Literal["open", "own form", "opens", "not full access", "sign-in", "open work"]
OPEN: State = "open"
"""The person's agent with full access takes the step on the same route, like the person."""
OWN_FORM: State = "own form"
"""The agent has a form of its own for the step, with the proof of its own key; it never gives the person's gesture."""
OPENS: State = "opens"
"""A defect: the agent is still refused, and `by` names the pull request that opens the step."""
NOT_FULL: State = "not full access"
"""The place refuses only who has no full access: an agent that acts as a session (rule E-72), or nobody at all."""
SIGN_IN: State = "sign-in"
"""The person's own sign-in, registration or recovery, before anybody is signed in: an agent signs with its own key."""
OPEN_WORK: State = "open work"
"""A defect that has no pull request yet: `step` names its row of ADR-4749 section 4, and `WORK` holds for that row the
written reason and what follows. A row without its reason fails; only a standing rule keeps a step with the person
(`WITH_THE_PERSON`, `KEPT`)."""

Asks = Literal["confirmation", "passkey", "approval", "caller", "computer"]
"""What the place asks for: the person's single-use confirmation, a gesture on a passkey, an approval a passkey gave, a
kind of caller, or a computer of the person."""
FOR_THE_PERSON: frozenset[Asks] = frozenset({"confirmation", "passkey", "approval"})
"""What only the person can give: such a place always names the pull request that opens it, never `OPEN_WORK`."""

OPENERS: Mapping[str, str] = {
    "#5003": "group A: agents, sign-in and keys",
    "#5312": "group B: approval keys, deploy devices, deploy signatures and the release approval",
    "#4990": "group C: acts on GitHub with the person's own account",
    "#5610": "group C: deleting a branch on GitHub",
    "#5429": "group D: screens, and the switch and the release of the laptop bridge",
    "#5546": "group D: opening a screen from the hosted orchestrator",
    "#5552": "group D: serving the laptop bridge from the hosted orchestrator",
    "#5576": "group D: the protection level of the person's own laptop",
    "#5813": "group D: the mail provider login and the personal vault",
    "#5505": "group D: the mail provider login inside a session",
    "#5431": "group D: the terminal of a session and a task another orchestrator of the person leads",
    "#5556": "group D: the messages of the linked Telegram account",
    "#5430": "group D: the sign-in pages the tool opens and waits for",
}
"""The pull requests that open steps, each with its group of ADR-4749 section 4."""


WITH_THE_PERSON = "stays with the person"
"""A row no pull request opens: a standing rule keeps the step with the person, and `KEPT` holds that rule."""


@dataclass(frozen=True)
class Beyond:
    """A row of ADR-4749 section 4 that has no place `scan` finds: `what` it is and `by`, the pull request that opens
    it, `OPEN_WORK` with its entry in `WORK`, or `WITH_THE_PERSON` with its entry in `KEPT`."""

    step: str
    what: str
    by: str


BEYOND: tuple[Beyond, ...] = (
    Beyond("C2", "deleting a branch on GitHub", "#5610"),
    Beyond("C2", "the other acts a person does directly on github.com", OPEN_WORK),
    Beyond("D4", "the protection level of the person's own laptop", "#5576"),
    Beyond("D6", "the mail provider login inside a session", "#5505"),
    Beyond("D7", "showing a value of the personal vault", "#5813"),
    Beyond("D8", "the terminal of a session", "#5431"),
    Beyond("D9", "acting as support", WITH_THE_PERSON),
    Beyond("D12", "the messages of the linked Telegram account", "#5556"),
    Beyond("D13", "a task or pull request another orchestrator of the person leads", "#5431"),
    Beyond("D15", "the sign-in of a mailbox and of the Telegram account of the vault", OPEN_WORK),
)
"""The rows beyond the places of the hub's source, so that every row names who opens it or the rule that keeps it."""

KEPT: Mapping[str, str] = {
    "D9": (
        "the DFX credentials stay protected with the person's hardware key, which is the standing rule on secrets,"
        " so no pull request opens the step"
    ),
}
"""The rows in the state `WITH_THE_PERSON`, each with the rule that keeps it: a row without one fails the guard."""


@dataclass(frozen=True)
class Work:
    """Open work without a pull request yet: the written `reason` and what `follows`."""

    reason: str
    follows: str


WORK: Mapping[str, Work] = {
    "C2": Work(
        "the general request for what a person does directly on github.com builds on #5610",
        "pull requests of their own after #5610, each named here with its number",
    ),
    "D15": Work(
        "#5430 brings the sign-in pages of the other commands first",
        "a pull request of its own after #5430",
    ),
}
"""The rows in the state `OPEN_WORK`, each with its reason: a row without one fails the guard."""


@dataclass(frozen=True)
class Place:
    """One place of the hub's source that asks for the person.

    `where` is `<file>::<function>` below `src/agent_hub/` and `signs` what `scan` finds there. `routes` are the routes
    that reach it (none: no route of a person does). `person` says what the person does there today and `agent` what
    the agent with full access does, or will do. `by` names what stands for the state: the pull request of `OPENS`,
    else the rule or the decision."""

    where: str
    signs: tuple[str, ...]
    asks: Asks
    step: str
    routes: tuple[str, ...]
    person: str
    state: State
    by: str
    agent: str


AGENTS = "POST /v1/me/agents"
PASSKEY_BEGIN = "POST /v1/passkeys/register/begin"
PASSKEY_FINISH = "POST /v1/passkeys/register/finish"
RECOVERY_BEGIN = "POST /v1/me/recovery/begin"
BUNDLE = "PUT /v1/me/bundles/{slot}"
CONFIRM = "POST /v1/me/step-confirmations/{confirmation_id}/confirm"
PROOF = "POST /v1/agent/step-confirmations/{confirmation_id}/proof"
APPROVAL_BEGIN = "POST /v1/me/approval-passkeys/register/begin"
APPROVAL_FINISH = "POST /v1/me/approval-passkeys/register/finish"
APPROVAL_REMOVE = "DELETE /v1/me/approval-passkeys/{credential_id}"
DEPLOY_TARGET = "POST /v1/workgroups/{wg}/deploy-targets"
DEPLOY_SIGN = "POST /v1/deploy-targets/{id}/signatures"
RELEASE_APPROVE = "POST /v1/workgroups/{wg}/release-approvals"
PERSON_ACT = "POST /v1/orgs/{org}/person-acts"
MERGE_REQUEST = "POST /v1/workgroups/{wg}/merge-requests"
TASKS = "POST /v1/tasks"
SCREEN_PASS = "POST /v1/vnc/{request}/passes"
DEVICE_REQUEST = "POST /v1/device-requests"
ORG_LOG = "POST /v1/orgs/{org}/log"
ORG_INVITES = "POST /v1/orgs/{org}/invites"
KAS = ("PUT /v1/orgs/{org}/kas", "DELETE /v1/orgs/{org}/kas", "POST /v1/orgs/{org}/kas/move")
HOST = ("PUT /v1/me/host", "POST /v1/me/host/poll", "POST /v1/me/host/answer", "PUT /v1/workgroups/{wg}/host")

PLACES: tuple[Place, ...] = (
    # --- the step confirmation itself (A10) ---
    Place(
        "stepconfirm/gate.py::_admit",
        ("code confirmation_required",),
        "confirmation",
        "A10",
        (APPROVAL_BEGIN, APPROVAL_FINISH, APPROVAL_REMOVE, DEPLOY_TARGET, DEPLOY_SIGN, PERSON_ACT),
        "confirms the stored request of the agent with a passkey gesture",
        OPENS,
        "#5312",
        "each route of the gate has its row in `GATE`; the removal of an approval key is proven by the agent itself",
    ),
    Place(
        "stepconfirm/person.py::confirm",
        ("passkey verify_assertion",),
        "passkey",
        "A10",
        (CONFIRM,),
        "gives a fresh passkey assertion for one stored request",
        OWN_FORM,
        "ADR-5003 section 8",
        "signs the statement of exactly this request with its own key (`stepconfirm.agent`)",
    ),
    Place(
        "stepconfirm/routes.py::post_step_confirmation_confirm",
        ("caller agent",),
        "caller",
        "A10",
        (CONFIRM, PROOF),
        "sends an assertion, never a proof",
        OWN_FORM,
        "ADR-5003 section 8",
        "sends its proof, never an assertion: each side proves itself in its own way",
    ),
    Place(
        "stepconfirm/agent.py::open_ask",
        ("reason human_only",),
        "confirmation",
        "A10",
        (PROOF, CONFIRM),
        "confirms a step outside `AGENT_PROVEN_STEPS`: adding an approval key, a deploy device, a deploy signature",
        OPENS,
        "#5312",
        "takes these steps with its own proof on their own routes; an act on GitHub it signs itself (#4990)",
    ),
    # --- agents, sign-in and keys (group A) ---
    Place(
        "agents/store.py::gesture_session",
        ("code pairing_gesture_required",),
        "passkey",
        "A1",
        (AGENTS,),
        "confirms a further agent in a browser session made by a passkey gesture for this pairing",
        OPEN,
        "ADR-5003",
        "confirms a further agent with a certificate its own key signed",
    ),
    Place(
        "agents/store.py::approval_session",
        ("passkey gesture_session",),
        "passkey",
        "A1",
        (AGENTS,),
        "as above: the gesture of the browser session",
        OPEN,
        "ADR-5003",
        "as above: its own key",
    ),
    Place(
        "agents/store.py::_admit",
        ("passkey approval_session",),
        "passkey",
        "A1",
        (AGENTS,),
        "as above: the gesture of the browser session",
        OPEN,
        "ADR-5003",
        "as above: its own key",
    ),
    Place(
        "agents/routes.py::_confirm",
        ("caller agent/session",),
        "caller",
        "A1",
        (AGENTS,),
        "a browser session or an agent; nobody else",
        NOT_FULL,
        "ADR-5003",
        "passes, and is checked for full access inside the transaction",
    ),
    Place(
        "agents/routes.py::_session_user",
        ("caller agent/session",),
        "caller",
        "A2",
        ("DELETE /v1/me/agents", "DELETE /v1/me/agents/{agent_id}"),
        "a browser session or an agent; nobody else",
        NOT_FULL,
        "ADR-5003",
        "passes like the person",
    ),
    Place(
        "agents/fullaccess.py::require_active_full",
        ("caller agent",),
        "caller",
        "A10",
        (),
        "is not asked: the check is for a request an agent signed",
        NOT_FULL,
        "ADR-4880",
        "passes when it is active and has full access; this is the one check inside an act",
    ),
    Place(
        "agents/passkeys.py::begin",
        ("passkey insert_ceremony",),
        "passkey",
        "A4",
        (PASSKEY_BEGIN,),
        "adds a passkey of their own after an assertion of one they have",
        OWN_FORM,
        "ADR-5003 section 8",
        "adds a passkey of the agent's own, which signs in that agent alone and ends with it",
    ),
    Place(
        "auth/passkeys_manage.py::begin_add",
        ("passkey insert_ceremony", "passkey verify_assertion"),
        "passkey",
        "A4",
        (PASSKEY_BEGIN,),
        "proves the addition with an assertion of an active passkey",
        OWN_FORM,
        "ADR-5003 section 8",
        "as above: a passkey of its own, on the same route",
    ),
    Place(
        "auth/register.py::begin",
        ("caller session",),
        "caller",
        "A4",
        (PASSKEY_BEGIN,),
        "adds a passkey signed in; an invitation registers without a sign-in",
        OWN_FORM,
        "ADR-5003 section 8",
        "is taken before this condition, to the form of its own",
    ),
    Place(
        "auth/register.py::_shape_check.check",
        ("caller agent", "caller agent/session"),
        "caller",
        "A4",
        (PASSKEY_FINISH,),
        "finishes the ceremony it began",
        OWN_FORM,
        "ADR-5003 section 8",
        "finishes only a ceremony this agent began, never one of the person",
    ),
    Place(
        "auth/register.py::finish",
        ("passkey take_ceremony", "passkey verify_registration"),
        "passkey",
        "A4",
        (PASSKEY_FINISH,),
        "creates the passkey in their authenticator",
        OWN_FORM,
        "ADR-5003 section 8",
        "creates its own passkey in an authenticator at its computer",
    ),
    Place(
        "auth/register.py::begin_invited",
        ("passkey create_ceremony",),
        "passkey",
        "sign-in",
        (PASSKEY_BEGIN,),
        "registers with an invitation, before any sign-in",
        SIGN_IN,
        "ADR-071",
        "registers an account of its own with its key (`POST /v1/agent/register`)",
    ),
    Place(
        "auth/login.py::begin",
        ("passkey create_ceremony",),
        "passkey",
        "sign-in",
        ("POST /v1/passkeys/login/begin",),
        "signs in with a passkey",
        SIGN_IN,
        "ADR-056",
        "signs every request with its own key and needs no session",
    ),
    Place(
        "auth/login.py::finish",
        ("passkey take_ceremony",),
        "passkey",
        "sign-in",
        ("POST /v1/passkeys/login/finish",),
        "signs in with a passkey",
        SIGN_IN,
        "ADR-056",
        "as above; a passkey of the agent's own signs in a browser for that agent alone",
    ),
    Place(
        "auth/ceremonies.py::create_ceremony",
        ("passkey insert_ceremony",),
        "passkey",
        "sign-in",
        (),
        "is not asked: the store of a ceremony, called by the places above",
        SIGN_IN,
        "ADR-056",
        "is not asked",
    ),
    Place(
        "auth/recovery.py::finish",
        ("passkey insert_ceremony",),
        "passkey",
        "A6",
        ("POST /v1/recovery/finish",),
        "recovers the account with the recovery code and creates a new passkey",
        SIGN_IN,
        "ADR-5003 section 8",
        "recovers with the code into a new agent; the ceremony is only for a recovery into a passkey",
    ),
    Place(
        "me/recovery_code.py::begin",
        ("passkey insert_ceremony",),
        "passkey",
        "A6",
        (RECOVERY_BEGIN,),
        "starts the ceremony whose assertion proves a step of the account",
        OPEN,
        "ADR-5003",
        "orders a new code of the person's on the same route (`recovery_new`)",
    ),
    Place(
        "me/recovery_code.py::take",
        ("passkey take_ceremony",),
        "passkey",
        "A6",
        (),
        "is not asked: it consumes the ceremony of an assertion for the places that call it",
        OWN_FORM,
        "ADR-5003 section 8",
        "is not asked: no place takes an assertion from an agent",
    ),
    Place(
        "me/recovery_code.py::verify_assertion",
        ("passkey check_client_data", "passkey check_sign_in_authenticator_data", "passkey verify_passkey_signature"),
        "passkey",
        "A6",
        (),
        "is not asked: it verifies the assertion for the places that call it",
        OWN_FORM,
        "ADR-5003 section 8",
        "is not asked: no place takes an assertion from an agent",
    ),
    Place(
        "me/routes.py::put_bundle",
        ("passkey verify_assertion", "reason human_only"),
        "passkey",
        "A6",
        (BUNDLE,),
        "replaces the recovery code with an assertion, or the key bundle of a passkey",
        OWN_FORM,
        "ADR-5003 section 8",
        "stages the bundle of a passkey and draws a recovery code of its own (`recovery new`)",
    ),
    Place(
        "orgs/routes.py::person_steps",
        ("reason human_only",),
        "caller",
        "A8",
        (ORG_LOG, ORG_INVITES),
        "makes an admin and confirms an organization",
        NOT_FULL,
        "rule E-72",
        "takes both with its own proof; only an agent that acts as a session is refused",
    ),
    Place(
        "http/pipeline.py::check_auth",
        ("caller session",),
        "caller",
        "gate",
        (),
        "passes the authentication class of the route",
        NOT_FULL,
        "ADR-056",
        "is decided before this condition, by `agents.scope.agent_allowed`: the rows of `GATE`",
    ),
    # --- production (group B) ---
    Place(
        "auth/approval_passkeys.py::begin",
        ("passkey insert_ceremony", "passkey verify_assertion"),
        "passkey",
        "B2",
        (APPROVAL_BEGIN,),
        "proves the registration of an approval key with an assertion of a passkey",
        OPENS,
        "#5312",
        "registers its own key as its approval key, which ends with the agent",
    ),
    Place(
        "auth/approval_passkeys.py::finish",
        ("passkey verify_registration",),
        "passkey",
        "B2",
        (APPROVAL_FINISH,),
        "creates the approval key in their authenticator",
        OPENS,
        "#5312",
        "as above: its own key",
    ),
    Place(
        "release/approvals.py::approve",
        ("passkey verify_approval",),
        "passkey",
        "B1",
        (RELEASE_APPROVE,),
        "signs the text of a release with an allowlisted approval key",
        OPENS,
        "#5312",
        "signs the same text with its own key in two rounds: the challenge, then the signed statement",
    ),
    Place(
        "release/gate.py::verify_approval",
        ("passkey verify_webauthn",),
        "passkey",
        "B1",
        (RELEASE_APPROVE,),
        "as above: the signature of the approval key",
        OPENS,
        "#5312",
        "as above: its own key",
    ),
    Place(
        "release/gate.py::_verified",
        ("passkey verify_approval",),
        "approval",
        "B1",
        (MERGE_REQUEST, PERSON_ACT),
        "the merge of a release counts the approvals passkeys gave",
        OPENS,
        "#5312",
        "the merge counts the approval its own key gave, once per person",
    ),
    Place(
        "release/text.py::refuse_unapproved",
        ("reason release_approval_required",),
        "approval",
        "B1",
        (MERGE_REQUEST,),
        "orders the merge of a release only through its approval",
        OPENS,
        "#5312",
        "gives that approval itself",
    ),
    Place(
        "personacts/store.py::create",
        ("reason release_approval_required",),
        "approval",
        "B1",
        (PERSON_ACT,),
        "merges a release only through its approval",
        OPENS,
        "#5312",
        "gives that approval itself",
    ),
    Place(
        "release/canary.py::require",
        ("reason release_approval_required",),
        "approval",
        "B5",
        (TASKS,),
        "starts the canary of a release they approved",
        OPENS,
        "#5312",
        "starts the canary of a release it approved",
    ),
    Place(
        "deploy/approval.py::verify_approval",
        ("passkey verify_webauthn",),
        "passkey",
        "B4",
        (),
        "the reader of a deploy mailbox counts the signature of a listed key",
        OPENS,
        "#5312",
        "the reader counts the signature of an agent its own verified log proves",
    ),
    Place(
        "deploy/approval.py::read",
        ("passkey verify_approval",),
        "approval",
        "B4",
        (),
        "as above: the reader of a deploy mailbox",
        OPENS,
        "#5312",
        "as above",
    ),
    # --- acts on GitHub (group C) ---
    Place(
        "personacts/routes.py::_sealed",
        ("reason human_only",),
        "confirmation",
        "C1",
        (PERSON_ACT,),
        "the browser seals and signs the request of the act",
        OPENS,
        "#4990",
        "seals and signs the request with its own key",
    ),
    # --- screens, bridges and secrets (group D) ---
    Place(
        "vnc/routes.py::require_computer",
        ("reason human_only",),
        "computer",
        "D3",
        (DEVICE_REQUEST,),
        "opens a screen on a computer of their own",
        OPENS,
        "#5546",
        "the agent on a computer of the person opens it alike; the hosted orchestrator opens it with #5546",
    ),
    Place(
        "hostbridge/service.py::require_personal",
        ("reason personal_agent_only",),
        "computer",
        "D4",
        HOST,
        "serves the bridge with the agent on their computer",
        OPENS,
        "#5552",
        "the hosted orchestrator switches and releases the bridge with #5429 and serves it with #5552",
    ),
    Place(
        "credentials/routes.py::reveal_org_kas.work",
        ("reason human_only",),
        "caller",
        "D5",
        ("POST /v1/orgs/{org}/kas/reveal",),
        "shows the password of the organization's mail provider login",
        OPENS,
        "#5813",
        "shows it on the proof of its own key",
    ),
    Place(
        "credentials/orgkas.py::admit",
        ("reason human_only",),
        "caller",
        "D6",
        KAS,
        "reads, stores, moves and removes that login",
        OPENS,
        "#5813",
        "the hosted orchestrator does the same; the agent on a computer of the person passes today",
    ),
    Place(
        "subscriptions/orgowned.py::_open_rotation",
        ("reason human_only",),
        "caller",
        "D6",
        ("POST /v1/orgs/{org}/credentials/rotate",),
        "rotates the organization's key while that login is stored",
        OPENS,
        "#5813",
        "the hosted orchestrator does the same; the agent on a computer of the person passes today",
    ),
)
"""Every place `scan` finds, with its state (module docstring)."""


@dataclass(frozen=True)
class Gated:
    """A route the request gate keeps from an agent: its row of ADR-4749 section 4 and the pull request that opens
    it."""

    step: str
    by: str
    person: str


GATE: Mapping[str, Gated] = {
    RELEASE_APPROVE: Gated("B1", "#5312", "approves a release with a passkey"),
    APPROVAL_BEGIN: Gated("B2", "#5312", "starts the registration of an approval key"),
    APPROVAL_FINISH: Gated("B2", "#5312", "finishes the registration of an approval key"),
    APPROVAL_REMOVE: Gated("B2", "#5003", "removes an approval key"),
    DEPLOY_TARGET: Gated("B3", "#5312", "registers a deploy device"),
    DEPLOY_SIGN: Gated("B4", "#5312", "signs a deploy"),
    PERSON_ACT: Gated("C1", "#4990", "acts on GitHub with their own account"),
    SCREEN_PASS: Gated("D1", "#5429", "takes the pass to a screen"),
}
"""Every route of `gate_routes`. A route of `agents.scope.AGENT_PROVEN_STEPS` names the pull request that gave the agent
its own proof for it; it leaves the gate with the pull request that opens its group."""

PROVEN_BY = "#5003"
"""The pull request whose list `agents.scope.AGENT_PROVEN_STEPS` is."""


def listed() -> frozenset[tuple[str, str]]:
    """`(place, sign)` of every row of `PLACES`."""
    return frozenset((place.where, sign) for place in PLACES for sign in place.signs)


def unlisted(found: frozenset[tuple[str, str]], rows: frozenset[tuple[str, str]]) -> list[str]:
    """What the scan found without a row, as `<place>: <sign>`."""
    return sorted(f"{where}: {sign}" for where, sign in found - rows)


HOW_TO_LIST = (
    "a step that asks for a confirmation, a passkey or an approval of the person is open to the person's agent with"
    " full access, with the proof of its own key (agent_hub.agents.proof, ADR-4880), or it has its row in"
    " tests/platform/hub/agents/person_steps.py with the pull request that opens it (KONZEPT E-107)"
)


# --- the document -----------------------------------------------------------------------------------------------------

DOCUMENT = ROOT / "docs" / "platform" / "agent-parity-inventory" / "person-steps.md"
PLACES_HEAD = "| Place | Found by | Asks for | Row | State | By |"
GATE_HEAD = "| Route of the gate | Row | The person | Opened by |"
BEYOND_HEAD = "| Row | What | By |"
WORK_HEAD = "| Row | Why it has no pull request yet | What follows |"
KEPT_HEAD = "| Row | The rule that keeps it with the person |"


def place_rows() -> Iterator[str]:
    """The rows of the table of places in the document, in the order of `PLACES`."""
    for place in PLACES:
        signs = ", ".join(sorted({sign.split(" ", 1)[0] for sign in place.signs}))
        yield f"| `{place.where}` | {signs} | {place.asks} | {place.step} | {place.state} | {place.by} |"


def gate_rows() -> Iterator[str]:
    """The rows of the table of gated routes in the document, in the order of `GATE`."""
    for route, gated in GATE.items():
        yield f"| `{route}` | {gated.step} | {gated.person} | {gated.by} |"


def beyond_rows() -> Iterator[str]:
    """The rows of the table of the rows beyond the hub's source in the document, in the order of `BEYOND`."""
    for row in BEYOND:
        yield f"| {row.step} | {row.what} | {row.by} |"


def work_rows() -> Iterator[str]:
    """The rows of the table of the open work in the document, in the order of `WORK`."""
    for step, work in WORK.items():
        yield f"| {step} | {work.reason} | {work.follows} |"


def kept_rows() -> Iterator[str]:
    """The rows of the table of the rows that stay with the person in the document, in the order of `KEPT`."""
    for step, rule in KEPT.items():
        yield f"| {step} | {rule} |"


def table(text: str, head: str) -> list[str]:
    """The rows of the table of `text` whose header line is `head`, without the header and its rule."""
    lines = text.splitlines()
    start = lines.index(head) + 2
    rows: list[str] = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        rows.append(line)
    return rows
