"""An account without a passkey is a valid state everywhere (rule E-27, KOR-62, ADR-071; rule E-19: the class, not
the single case).

An account of an agent alone has an identity, a recovery slot, `CK_1` and an active agent, but no `hub.passkey` row
and never a `hub.browser_session`. The places that may depend on those two tables are few and named here with the
reason why an account without them is fine there; a new hub module that reads them (a list, a count, a join that would
drop or refuse such an account) fails this test until it is reviewed and added. On the web client's side the views of
other members and of organizations never read passkeys, so an account of an agent appears like any member.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HUB = REPO_ROOT / "src" / "agent_hub"
WEB = REPO_ROOT / "web" / "src"
TABLES = re.compile(r"\bhub\.(?:passkey|browser_session)\b")
REVIEWED = {
    "agents/passkeys.py": (
        "excludes the person's passkeys and refuses their credential IDs for an agent's own passkey (ADR-5003): an agent"
        " account has none to exclude"
    ),
    "agents/store.py": "has_passkey: the one test 'account of a person or of an agent alone'; the gesture session",
    "auth/approval_keys.py": (
        "the active approval keys of a release, sign-in passkeys among them: only a person in the browser approves, an"
        " agent account has none and approves nothing"
    ),
    "auth/approval_passkeys.py": (
        "lists the caller's sign-in passkeys as approval keys (an empty list for an agent account) and refuses an"
        " approval passkey whose ID is a sign-in passkey"
    ),
    "auth/jobs.py": "deletes the rows of a released registration (zero rows of an agent account are fine)",
    "auth/keys.py": "resolves browser session keys only; agents resolve through hub.agent",
    "auth/login.py": "the passkey sign-in itself (an agent account never signs in this way)",
    "auth/passkeys_manage.py": "adding and removing passkeys (an agent account has none to remove)",
    "auth/recovery.py": "excludes the active passkeys from new options (an empty list for an agent account)",
    "auth/register.py": "inserts the passkey of a person's registration",
    "auth/sessions.py": "ends a browser session (an agent ends its access with agents revoke)",
    "me/bundle_stage.py": (
        "locks the person's passkey whose key bundle an agent stages (ADR-5003): an agent account has no such slot and"
        " writes its recovery slot directly"
    ),
    "me/passkeys.py": "pages of the caller's own passkeys (an agent account has none: an empty list, total 0)",
    "me/recovery_code.py": "the browser's proof for a code replacement; an agent's signed request is its own proof",
    "me/routes.py": "lists the passkeys in GET /v1/me (an empty list for an agent account)",
    "orgs/access.py": (
        "counts a member's passkeys and valid sessions for the admins (ADR-1811): an agent account counts once,"
        " with 0 passkeys and 0 sessions and its agents as its permanent access, never left out"
    ),
    "orgs/access_entries.py": (
        "pages of a member's passkeys, agents or valid sessions for the admins: an agent account has an empty list of"
        " passkeys and of sessions and its agents in theirs"
    ),
    "orgs/access_totals.py": (
        "the job's count of the same figures for the whole organization (ADR-1811 section 5): an agent account counts"
        " once, with 0 passkeys and 0 sessions"
    ),
    "subscriptions/rehearsal.py": "reads for the live sessions once after a database start (an agent account has none)",
}
MEMBER_VIEWS = ("ui/screens/members", "ui/screens/workgroups", "core/org")
WEB_REVIEWED = {
    "core/org/access.ts": "reads the hub's counts of the members' passkeys (ADR-1811); 0 is a valid count",
    "ui/screens/members/AccessParts.tsx": (
        "shows the hub's counts of the members' passkeys to admins (ADR-1811): an agent account shows 0 passkeys and"
        " its agents, like any member"
    ),
    "ui/screens/members/AccessEntries.tsx": (
        "the lists of the dialog above in a file of their own, for admins: number and times of each entry as the hub"
        " gives them; the dialog asks for no list whose count is 0, so an agent account shows its agents alone"
    ),
    "ui/screens/members/MemberAccessScreen.tsx": (
        "the same list on a page of its own, for admins: an agent account has an empty list of passkeys there"
    ),
    "ui/screens/members/paths.ts": "names the kinds of that page in a comment; builds its address and reads nothing",
    "ui/screens/members/routes.tsx": "names the kinds of that page in a comment; registers its route and reads nothing",
}
"""The member views that show the hub's figures of a member's passkeys, each with the reason why an account without
one is shown like any other member there."""


def hub_modules() -> set[str]:
    return {
        path.relative_to(HUB).as_posix()
        for path in HUB.rglob("*.py")
        if TABLES.search(path.read_text(encoding="utf-8"))
    }


def test_every_hub_module_that_reads_passkeys_or_sessions_is_reviewed() -> None:
    assert sorted(hub_modules() - set(REVIEWED)) == []


def test_the_review_list_names_no_module_that_no_longer_reads_them() -> None:
    assert sorted(set(REVIEWED) - hub_modules()) == []


def test_the_member_views_of_the_web_client_never_read_passkeys() -> None:
    readers = [
        path.relative_to(WEB).as_posix()
        for view in MEMBER_VIEWS
        for path in (WEB / view).rglob("*.ts*")
        if "passkey" in path.read_text(encoding="utf-8").lower()
    ]
    assert sorted(set(readers) - set(WEB_REVIEWED)) == []
    assert sorted(set(WEB_REVIEWED) - set(readers)) == []
    assert all((WEB / view).is_dir() for view in MEMBER_VIEWS)
