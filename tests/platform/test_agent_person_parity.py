"""An agent is never more and never less than its user (11-agent-access.md section 6, `agent_hub.agents.scope`; owner
rule of 2026-11-23): no place in the hub or the runner may compare the **signed author** of something with a
**person** directly, without mapping the user's own-identity agent to its user.

The signed author of an event, a community message, a credential record or a local-session input is the agent's own ID
when the user's own-identity agent wrote it (ADR-082); a person (`user`, `owner`, `triggered_by`, `created_by`, the
requester, the starter) is always a user ID. A direct comparison of the two treats the agent as a stranger: its local
input is refused, its prompt cannot be withdrawn, its consumption is unattributed. The mapping is
`agent_hub.agents.store.acting_user` at the hub, `OrgState.acting` in the runner (and SQL that resolves the author
through `hub.agent`).

The scan reads every module of `src/agent_hub` and `src/agent_runner`:

- **Comparisons** (`==`, `!=`, `is`, `is not` in the syntax tree): one side names a signed author (`author`,
  `author_id`, `.author`, `["author"]`, the `requester` or `signer` of a request, `actor(...).id`, `appender.id`),
  the other a person (`user`, `user_id`, `owner`, `owner_id`, `triggered_by`, `created_by`, `starter`, `caller`,
  `person`), and neither side goes through the mapping (`acting`).
- **SQL** (string constants): `author_id` compared with a parameter or with a person column (`= %s`, `<> %(x)s`,
  `= e.recipient_id` ...) in a statement that does not resolve the author through `hub.agent` and does not read
  `runner.prompt_event` (whose `author_id` the runner stores as the acting person).

Every finding must be fixed or listed in `ALLOWED` with the reason why it is no person check: the binding of a signed
header to its signer (the author must be the key that signed, not its user), the written exceptions of
11-agent-access.md section 6 (WebAuthn ceremonies, a person's passkey approval of a new main orchestrator, checks for
humans such as captchas) and an action an ADR reserves for the person in writing (ADR-465 section 2: the operator's
py-spy capture). A new direct comparison therefore fails here until it maps the agent to its user or names
its reason. `test_the_scan_finds_the_known_defects` keeps the scanner itself honest with the defects it was written
for.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED = (REPO_ROOT / "src" / "agent_hub", REPO_ROOT / "src" / "agent_runner")

AUTHOR = re.compile(
    r"(?<![A-Za-z0-9_])(author|author_id|requester|signer)(?![A-Za-z0-9_])|\[['\"]author['\"]\]"
    r"|(?<![A-Za-z0-9_])actor\([^)]*\)\.id\b|(?<![A-Za-z0-9_])appender\.id\b"
)
PERSON = re.compile(
    r"(?<![A-Za-z0-9_])(user|user_id|owner|owner_id|triggered_by|created_by|starter|caller|person)(?![A-Za-z0-9_])"
)
MAPPED = re.compile(r"acting")
SQL_AUTHOR = re.compile(
    r"author_id\s*(=|<>|!=)\s*(%s|%\(\w+\)s|\w+\.(user_id|owner_id|recipient_id|triggered_by|created_by))"
    r"|(user_id|owner_id|recipient_id|triggered_by|created_by)\s*(=|<>|!=)\s*\w*\.?author_id",
    re.IGNORECASE,
)
SQL_MAPPED = re.compile(r"hub\.agent\b|runner\.agent\b|runner\.prompt_event\b")
"""SQL that resolves the author through the agent table, or reads `runner.prompt_event`, whose `author_id` is stored
as the acting person already (`agent_runner.prompts.consumers.keep_prompt`: `OrgState.acting` maps an agent to its
user)."""

SIGNER = "binds a signed header to the key that signed it: the author must be the signer itself, not its user"

COMMUNITY_STATE = (
    "the community state of one community identity (ADR-082: the own-identity agent is a community member"
    " of its own): whether this identity posted and which messages are unread for it - no right is decided"
)

GITHUB_AUTHOR = (
    "a GitHub user ID of a review comment compared with the GitHub user who opened the pull request, as the A38 guard"
    " selects a review (agent_cli.a38_review); no signed author of the platform and no person of it"
)


ALLOWED: dict[tuple[str, str], str] = {
    # the hub's copies of the A38 guard's review selection (ADR-1316 P5, `agent_hub.automerge.rules`): a GitHub user ID
    # of a comment against the pull request's GitHub author, the guard's own rule - no signed author of the platform
    ("agent_hub/automerge/rules/guard_copy.py", "user.get('id') != author_id"): GITHUB_AUTHOR,
    ("agent_hub/automerge/rules/guard_reviews.py", "user.get('id') != author_id"): GITHUB_AUTHOR,
    # the hub's copy of the visual baseline carry (ADR-1525): the same guard rule for the visual review comment
    ("agent_hub/automerge/rules/visual_copy.py", "user.get('id') != author_id"): GITHUB_AUTHOR,
    # `user` is the community identity of the caller (the agent's own ID for its agent, `community.routes`)
    ("agent_hub/community/store.py", "author == user"): SIGNER + " (an identical repeat of a stored message)",
    ("agent_hub/community/store.py", "header['author'] != str(user)"): SIGNER,
    ("agent_hub/community/store.py", "SQL: SELECT 1 FROM hub.community_message WHERE author_id = %s LIMIT 1"): (
        COMMUNITY_STATE
    ),
    (
        "agent_hub/community/store.py",
        "SQL: SELECT count(*) FROM hub.community_message WHERE seq > %s AND author_id <> %s AND deleted_at IS NULL",
    ): COMMUNITY_STATE,
    # ADR-691 section 3: a run of the platform's own CI belongs to the device that wrote its first `ci.check` event
    (
        "agent_hub/events/store.py",
        "SQL: SELECT 1 FROM hub.event WHERE kind = %s AND ref = %s AND (author_id <> %s OR task_id IS DISTINCT FROM %s)"
        " LIMIT 1",
    ): (
        SIGNER + " (the author of a stored `ci.check` of the run against the device that signed this one; no person is"
        " compared)"
    ),
    # ADR-082 section 9.14: the key a stored subscription record must verify under; the owner's own agent signs with its
    # own key and is found among the readers of the owner's `CK` (`Writers.readers`), never as the owner
    ("agent_hub/subscriptions/verdict.py", "author_id == owner"): (
        SIGNER + " (a record the owner signed verifies under the owner's registered identity key)"
    ),
    # ADR-3819: `author_id` is a column the statement writes, GitHub's number of the pull request's author
    (
        "agent_hub/personacts/outside.py",
        "SQL: UPDATE hub.person_pull SET read_at = %(read_at)s, waiting = asked_at > %(read_at)s, stale = false,"
        " outcome = %(outcome)s, account_id = %(account)s, role = %(role)s, state = %(state)s, draft = %(draft)s,"
        " base = %(base)s, head = %(head)s, head_sha = %(head_sha)s, node_id = %(node_id)s, conflict = %(conflict)s,"
        " word = %(word)s, author_id = %(author_id)s, methods = %(methods)s, method = %(method)s, ruled = %(ruled)s,"
        " frozen = %(frozen)s, acts = %(acts)s"
        " WHERE person_id = %(person)s AND org_id = %(org)s AND repo = %(repo)s AND number = %(number)s",
    ): (
        "the statement stores the GitHub user ID of the pull request's author and compares nothing with it; no signed"
        " author of the platform"
    ),
    # ADR-465 section 2: a py-spy capture of a platform process starts only on a request the operator signed personally
    ("agent_runner/profiling/requests.py", "flow.requester == flow.user"): (
        "a profile of a platform process is started by the operator in person only, never by one of the operator's"
        " agents - the written decision of ADR-465 section 2"
    ),
}
"""`(path below src, the comparison as `ast.unparse` writes it)` -> why it is no person check."""


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    text: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.path, self.text)


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT / "src").as_posix()


def compares(source: str) -> Iterator[tuple[int, str]]:
    """`(line, comparison)` of every `==`/`!=`/`is`/`is not` between a signed author and a person without mapping."""
    return _compares(_nodes(source))


def _nodes(source: str) -> tuple[ast.AST, ...]:
    """Every node of `source`; the scan of the repository parses and walks a module once for both of its rules."""
    return tuple(ast.walk(ast.parse(source)))


def _compares(nodes: tuple[ast.AST, ...]) -> Iterator[tuple[int, str]]:
    for node in nodes:
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for index, op in enumerate(node.ops):
            if not isinstance(op, ast.Eq | ast.NotEq | ast.Is | ast.IsNot):
                continue
            left, right = ast.unparse(operands[index]), ast.unparse(operands[index + 1])
            if MAPPED.search(left) or MAPPED.search(right):
                continue
            crossed = (AUTHOR.search(left) and PERSON.search(right)) or (AUTHOR.search(right) and PERSON.search(left))
            if crossed and not (AUTHOR.search(left) and AUTHOR.search(right)):
                yield node.lineno, f"{left} {_OPS[type(op)]} {right}"


_OPS: dict[type[ast.cmpop], str] = {ast.Eq: "==", ast.NotEq: "!=", ast.Is: "is", ast.IsNot: "is not"}


def statements(source: str) -> Iterator[tuple[int, str]]:
    """`(line, SQL)` of every string constant (and f-string part) that compares `author_id` directly."""
    return _statements(_nodes(source))


def _statements(nodes: tuple[ast.AST, ...]) -> Iterator[tuple[int, str]]:
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        elif isinstance(node, ast.JoinedStr):
            text = "".join(str(part.value) for part in node.values if isinstance(part, ast.Constant))
        else:
            continue
        if SQL_AUTHOR.search(text) and not SQL_MAPPED.search(text):
            yield node.lineno, text


@cache
def findings() -> tuple[Finding, ...]:
    found: list[Finding] = []
    for root in SCANNED:
        for path in sorted(root.rglob("*.py")):
            nodes = _nodes(path.read_text(encoding="utf-8"))
            relative = _relative(path)
            found += [Finding(relative, line, text) for line, text in _compares(nodes)]
            found += [Finding(relative, line, f"SQL: {text}") for line, text in _statements(nodes)]
    return tuple(sorted(set(found), key=lambda item: (item.path, item.line, item.text)))


def test_no_direct_comparison_of_a_signed_author_with_a_person() -> None:
    unexplained = [f"{item.path}:{item.line}: {item.text}" for item in findings() if item.key not in ALLOWED]
    assert unexplained == []


def test_every_allowed_comparison_still_exists() -> None:
    present = {item.key for item in findings()}
    assert [key for key in ALLOWED if key not in present] == []
    assert all(len(reason) > 20 for reason in ALLOWED.values())


@pytest.mark.parametrize(
    "source",
    [
        # agent_hub/sessions/localinput.py before the fix: the starter's agent was refused
        "if found[6] != user or author != str(user):\n    raise HubError('input_forbidden')",
        # agent_hub/tasks/queue.py: only the person's own prompt, the agent's was another person's
        "if author[0] != user:\n    raise HubError('forbidden')",
        # agent_runner/localsessions/adopt.py (first version, removed): the Mac dropped the agent's message
        "if event.author != adopted.desired.owner_id:\n    reason = 'author'",
        # agent_hub/community/store.py delete: the agent could not delete its user's message as its author
        "if author == user:\n    role = 'author'",
    ],
)
def test_the_scan_finds_the_known_defects(source: str) -> None:
    assert list(compares(source)) != []


@pytest.mark.parametrize(
    "sql",
    [
        # agent_hub/billing/outbox.py before the fix: the consumption of a task only the agent wrote was unattributed
        "SELECT 1 FROM hub.event WHERE task_id = %s AND kind = 'prompt' AND author_id = %s LIMIT 1",
        # agent_hub/notifications/rules.py: the waiting notice went to the agent's ID
        "SELECT 1 FROM hub.notification n WHERE n.kind = %s AND n.recipient_id = e.author_id",
    ],
)
def test_the_scan_finds_the_known_sql_defects(sql: str) -> None:
    assert list(statements(repr(sql))) != []


def test_the_scan_accepts_the_mapping() -> None:
    assert list(compares("if acting_user(connection, author) != user:\n    pass")) == []
    assert list(compares("if state.acting(event.author) != owner:\n    pass")) == []
    assert list(compares("if author == other_author:\n    pass")) == []
    mapped = (
        "SELECT 1 FROM hub.event WHERE author_id = %s OR author_id IN (SELECT id FROM hub.agent WHERE user_id = %s)"
    )
    assert list(statements(repr(mapped))) == []
    # the runner keeps a prompt's author as the acting person (agent_runner/modes/quote.py, KOR-75)
    acting = "SELECT e.event_id FROM runner.prompt_event e WHERE e.author_id = %s"
    assert list(statements(repr(acting))) == []
    assert findings(), "the scan reads the sources"
