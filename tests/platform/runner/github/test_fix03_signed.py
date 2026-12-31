"""U-RUN-github (FIX-03): a task commit is never silently unsigned, through the operation pipeline against the GitHub
double. A commit that cannot be signed is refused with the identity to use; `signing: "none"` needs the workgroup's
`unsigned_commits`; without an explicit choice an identity that signs and may write the repository is preferred;
`github.list_identities` lists a company record added at the hub after another record of its owner was cached (the
cause of the missing identity of 2026-12-02); the push and the rebase name GitHub's verification of each new commit, and
`github.list_commits` names it for every commit of a pull request."""

from __future__ import annotations

import asyncio
import copy
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import identities
from agent_runner.credentials.identities import Identity
from agent_runner.github import commit, identity, merge_base, push
from agent_runner.github.client import GitHubOptions
from agent_runner.orgs.db import session as store_session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sessions import records as session_records
from agent_runner.subagents import guest_features

from ..credentials.identity_kit import ORG_A, IdentityHub, choose, deliver, identity_body
from ..credentials.kit import ALICE, ck
from ..operations.kit import TASK, WG
from .conftest import REPO, TOKEN
from .run10_kit import R10, MockDouble, NoGit, known_user, refused, run10, user_signing_key, world, writes
from .test_app_pipeline import BOT as APP_BOT
from .test_app_pipeline import app_body, app_world

BOT_SEED = bytes(range(32, 64))
BOT_TOKEN = "double-bot-token"  # not a secret: the double only compares it
COMMIT = {"repo": REPO, "branch": "work", "message": "Change."}


def seeded() -> dict[str, Any]:
    """The RUN-10 world plus the company account `octo-bot` (103) with its signing key, reaching the repository."""
    data = copy.deepcopy(world())
    data["users"].append(
        {
            "login": "octo-bot",
            "id": 103,
            "name": None,
            "email": None,
            "tokens": [BOT_TOKEN],
            "ssh_signing_keys": [user_signing_key(BOT_SEED)["public"]],
        }
    )
    data["installations"][0]["users"].append("octo-bot")
    return data


def bot_body(**extra: Any) -> dict[str, Any]:
    """The body of the account `octo-bot` (103). A person's token acts as the person's own record; a record of an
    organization acts only as its GitHub App or the operator's account (ADR-681 section 7), so a keyed `octo-bot` the
    acting person may use is one of her own records here (`owner=ALICE`)."""
    return identity_body(login="octo-bot", user_id=103, token=BOT_TOKEN, **extra)


def with_app(data: dict[str, Any]) -> dict[str, Any]:
    """`data` with the organization's GitHub App `octo-agent` installed for `hello` and `second` (ADR-681)."""
    found = app_world()
    data["apps"] = found["apps"]
    data["installations"].append(found["installations"][-1])
    return data


class Kit:
    def __init__(self, r: R10) -> None:
        self.r = r
        self.env = r.ok.env
        self.hub = IdentityHub(self.env.hub).install()

    async def start(self) -> str:
        async with store_session(self.env.pool) as conn:
            await store_scope_key(conn, self.env.sync.storage_key, ("cred", ORG_A, 1), ck(ORG_A, 1), source="wrap")
        sid = await self.r.session()
        await deliver(self.env.pool, ALICE, 1, task_id=TASK, session_id=sid)
        op = await self.r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        return sid

    def change(self, sid: str, text: str) -> None:
        (self.r.guest.work(sid) / "repos" / "octo-org" / "hello" / "README.md").write_text(text)


def verification(github: Any, sha: str) -> tuple[bool, str]:
    found = github.double.world.repo("octo-org", "hello").verification(sha)
    return found.verified, found.reason


def test_a_commit_that_cannot_be_signed_is_refused_with_the_identity_to_use(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The committer (a record of the person's account without a key; no record of that account holds one) cannot
    sign: refused `identity_unavailable` before anything reaches GitHub, naming the record that signs and may write the
    repository. Without such a record the refusal names what a person can do."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        unkeyed = kit.hub.add(identity_body(token=TOKEN), owner=ALICE)
        sid = await kit.start()
        kit.change(sid, "one\n")
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": unkeyed})
        assert refused(op) == "identity_unavailable"
        assert op.answer is not None
        assert op.answer["error"]["message"] == commit.NO_KEY + commit.NO_SIGNER
        bot = kit.hub.add(bot_body(signing_key=user_signing_key(BOT_SEED)), owner=ALICE)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": unkeyed})
        assert refused(op) == "identity_unavailable"
        assert op.answer is not None
        step = commit.USE_SIGNER.format(identity=bot, login="octo-bot", repo=REPO)
        assert op.answer["error"]["message"] == commit.NO_KEY + step
        # `signing: "none"` without the workgroup's permission, by a committer whose commits cannot be signed: the
        # refusal names the identity that signs, not "leave none out"
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": unkeyed, "signing": "none"})
        assert refused(op) == "identity_forbidden"
        assert op.answer is not None
        assert op.answer["error"]["message"] == commit.UNSIGNED_POLICY + step
        assert not [path for path in github.paths() if path.startswith("POST") and "git/commits" in path]
        # the named identity commits signed, and GitHub verifies it
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": bot})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert verification(github, op.result["commit_sha"]) == (True, "valid")

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_unsigned_needs_the_request_and_the_workgroup(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """`signing: "none"` is refused `identity_forbidden` while the workgroup does not allow unsigned commits (the
    default), with the identity to use; once `unsigned_commits` is set the commit is unsigned as asked."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        sid = await kit.start()
        kit.change(sid, "two\n")
        op = await r.run(sid, "github.commit", {**COMMIT, "signing": "none"})
        assert refused(op) == "identity_forbidden"
        assert op.answer is not None
        # the committer's commits are signed: the next step is to leave `none` out, not to connect a key
        keep = commit.KEEP_SIGNED.format(login="octo-user")
        assert op.answer["error"]["message"] == commit.UNSIGNED_POLICY + keep
        await r.ok.settings([REPO], unsigned_commits=True)
        op = await r.run(sid, "github.commit", {**COMMIT, "signing": "none"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert verification(github, op.result["commit_sha"]) == (False, "unsigned")
        assert op.checked is not None
        assert op.checked["data"]["commit"]["signing"] == "none"
        kit.change(sid, "three\n")
        op = await r.run(sid, "github.commit", COMMIT)  # the default is still signed
        assert op.result is not None
        assert verification(github, op.result["commit_sha"]) == (True, "valid")

    run10(store_dsn, github, tmp_path, body)


def test_without_a_choice_an_identity_that_signs_and_may_write_is_preferred(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The person's primary record holds no key and no record of its account does: without `github_identity`, a choice
    or a default the commit is made by the company record that signs and may write the repository - the
    organization's GitHub App, whose commits GitHub signs (ADR-681) - never unsigned. A keyed record that may not write
    the repository, or an App that is not enabled for the workgroup, is not taken."""
    data = with_app(seeded())
    data["users"].append(
        {
            "login": "read-bot",
            "id": 104,
            "name": None,
            "email": None,
            "tokens": ["double-read-token"],
            "ssh_signing_keys": [user_signing_key(bytes(range(64, 96)))["public"]],
        }
    )
    github = start_github(world=data)

    async def body(r: R10) -> None:
        kit = Kit(r)
        reader = identity_body(
            login="read-bot", user_id=104, token="double-read-token", signing_key=user_signing_key(bytes(range(64, 96)))
        )
        kit.hub.add(reader, owner=ALICE)  # no access to the repository at all
        hidden = kit.hub.add(app_body(), owner=ORG_A, kind="org")
        sid = await kit.start()
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        kit.change(sid, "four\n")
        op = await r.run(sid, "github.commit", COMMIT)
        assert refused(op) == "identity_unavailable"  # nothing usable signs: loud, not unsigned
        assert op.answer is not None
        assert op.answer["error"]["message"] == commit.NO_KEY + commit.NO_SIGNER
        await choose(kit.env.pool, enabled=[(hidden, WG)], session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.commit", COMMIT)
        assert op.state == "succeeded", op.answer
        assert op.checked is not None
        assert op.checked["data"]["github_identity"] == hidden
        assert op.result is not None
        assert verification(github, op.result["commit_sha"]) == (True, "valid")
        # reads keep the order of ADR-078: no preference, no extra request (`identity.PREFERRING`)
        read = await r.run(sid, "github.get_pull_request", {"repo": REPO, "number": 1})
        assert read.state == "succeeded", read.answer
        assert read.checked is not None
        assert read.checked["data"]["github_identity"] != hidden
        # the push names GitHub's verification of the new commit
        sha = op.result["commit_sha"]
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})
        assert pushed.state == "succeeded", pushed.answer
        assert pushed.result is not None
        assert pushed.result["commits"] == [{"sha": sha, "verification": {"verified": True, "reason": "valid"}}]

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_the_identity_list_names_a_record_added_after_its_owner_was_cached(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Regression of 2026-12-02 10:36 UTC: a company record of the organization was cached (without a key); the record
    with a key was added at the hub later. The list read the owner at the hub only while nothing of it was cached, so
    the new record stayed missing until the owner's `credentials` hint reached the device (about 25 minutes). Now the
    owner is listed at every call. `signing` says whether the identity's commits are signed."""
    github = start_github(world=with_app(seeded()))

    async def body(r: R10) -> None:
        kit = Kit(r)
        sid = await kit.start()
        plain = kit.hub.add(bot_body(source="operator"), owner=ORG_A, kind="org")  # the operator's account
        unusable = kit.hub.add(bot_body(signing_key=user_signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await identities.sync_owner(kit.env.context, ORG_A)  # the organization's records are cached now
        keyed = kit.hub.add(app_body(), owner=ORG_A, kind="org")  # its GitHub App, added at the hub later
        op = await r.run(sid, "github.list_identities", {})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        found = {item["id"]: item for item in op.result["identities"]}
        assert keyed in found
        assert (found[keyed]["login"], found[keyed]["signing"], found[keyed]["source"]) == (APP_BOT, True, "task_org")
        # the operator's account holds no key, and a person's token stored as a company account is not listed
        assert found[plain]["signing"] is False
        assert unusable not in found
        own = next(item for item in op.result["identities"] if item["primary"])
        assert own["signing"] is True

    run10(store_dsn, github, tmp_path, body)


def test_an_identity_without_any_key_of_its_account_is_listed_as_not_signing(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        sid = await kit.start()
        # claims octo-user's account (101) with a key, but its token is octo-bot's at GitHub: it never lends its key
        claimed = identity_body(login="octo-bot", user_id=101, token=BOT_TOKEN, signing_key=user_signing_key(BOT_SEED))
        kit.hub.add(claimed, owner=ORG_A, kind="org")
        op = await r.run(sid, "github.list_identities", {})
        assert op.result is not None
        own = next(item for item in op.result["identities"] if item["primary"])
        assert own["signing"] is False

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_the_commits_of_a_pull_request_with_their_verification(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`github.list_commits`: the seeded pull request #1 holds an unsigned commit; a signed commit pushed onto its
    branch is listed verified."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        sid = await kit.start()
        listed = await r.run(sid, "github.list_commits", {"repo": REPO, "number": 1})
        assert listed.state == "succeeded", listed.answer
        assert listed.result is not None
        assert listed.result["truncated"] is False
        assert [item["verification"] for item in listed.result["commits"]] == [
            {"verified": False, "reason": "unsigned"}
        ]
        # the commit stands on the branch it goes to (`commit.on_base`)
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        kit.change(sid, "five\n")
        op = await r.run(sid, "github.commit", {**COMMIT, "branch": "feature"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": sha})
        assert pushed.state == "succeeded", pushed.answer
        listed = await r.run(sid, "github.list_commits", {"repo": REPO, "number": 1})
        assert listed.result is not None
        assert listed.result["commits"][-1] == {"sha": sha, "verification": {"verified": True, "reason": "valid"}}
        # a push to the commit the branch is at already names nothing new
        again = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": sha}, key="again")
        assert again.result is not None
        assert again.result["commits"] == []

    run10(store_dsn, github, tmp_path, body)


# --- the pieces -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"commit": {"verification": {"verified": True, "reason": "valid"}}}, {"verified": True, "reason": "valid"}),
        (
            {"commit": {"verification": {"verified": "yes", "reason": "Odd Reason"}}},
            {"verified": False, "reason": "unknown"},
        ),
        ({"commit": {}}, {"verified": False, "reason": "unknown"}),
        (None, {"verified": False, "reason": "unknown"}),
    ],
)
def test_verification_reads_githubs_answer_or_says_unknown(answer: object, expected: dict[str, Any]) -> None:
    assert push.verification(answer) == expected


def test_an_odd_parent_ends_the_walk_of_the_push_without_failing_it() -> None:
    """`push.brought` reads after the branch moved: a parent GitHub answers as no object ends the walk."""
    first, second = "a" * 40, "b" * 40
    answers = {first: {"commit": {"verification": {"verified": True, "reason": "valid"}}, "parents": ["odd"]}}

    class Client(NoGit):
        async def request(self, _method: str, path: str) -> Any:
            return SimpleNamespace(data=answers[path.rsplit("/", 1)[1]])

    client: Any = Client()
    found = asyncio.run(push.brought(client, REPO, first, None, {first, second}))
    assert found == [{"sha": first, "verification": {"verified": True, "reason": "valid"}}]


def test_a_guest_without_the_change_receives_no_verification_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """`guest_features.without_verification` and `answer_for`: a guest without the change `VERIFICATION` (FIX-03,
    ADR-491) validates answers against its older contracts - the push's list `commits` and the rebase's `written` are
    left out, the rebase's count `commits` stays; a guest with the change gets them."""
    checked = {"verified": True, "reason": "valid"}
    pushed = {"status": "succeeded", "result": {"branch": "b", "commits": [{"sha": "a" * 40, "verification": checked}]}}
    rebased = {"status": "succeeded", "result": {"commits": 2, "written": [{"sha": "a" * 40, "verification": checked}]}}
    assert guest_features.without_verification(pushed) == {"status": "succeeded", "result": {"branch": "b"}}
    assert guest_features.without_verification(rebased) == {"status": "succeeded", "result": {"commits": 2}}
    failed = {"status": "failed", "error": {"code": "not_found"}}
    assert guest_features.without_verification(failed) == failed
    assert guest_features.VERIFICATION.name == "FIX-03"
    changes: dict[str, list[str]] = {"vm-old": [], "vm-new": ["FIX-03"]}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    nothing: Any = None
    assert asyncio.run(guest_features.answer_for(nothing, "vm-old", pushed))["result"] == {"branch": "b"}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", pushed)) == pushed


def test_one_scan_for_keyed_writers_per_pre_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """`identity.keyed_writer` in a pre-check (`SCANS`): the first answer for a repository is reused - also for a
    refusal's next step that leaves another record out - and scanned again only when the kept writer is the record
    left out; without a pre-check nothing is kept."""
    writer = identity.Keyed(Identity("w", ORG_A, "org", False, 1, {}), identity.TASK_ORG, 103, "octo-bot")
    scanned: list[bool] = []

    async def keyed(*_args: Any, listed: bool = False, **_named: Any) -> list[identity.Keyed]:
        scanned.append(listed)
        return [writer]

    async def may_write(*_args: Any, **_named: bool) -> bool:
        return True

    monkeypatch.setattr(identity, "keyed", keyed)
    monkeypatch.setattr(identity, "may_write", may_write)
    nothing: Any = None

    def find(repo: str, skip: str | None = None, fork: bool = False) -> identity.Keyed | None:
        return asyncio.run(
            identity.keyed_writer(nothing, nothing, nothing, nothing, repo, skip=skip, through_fork=fork)
        )

    assert find(REPO) is writer  # no pre-check: scanned, nothing kept
    token = identity.SCANS.set({})
    try:
        assert find(REPO) is writer
        assert len(scanned) == 2
        assert find(REPO, skip="other") is writer  # kept
        assert len(scanned) == 2
        assert find(REPO, skip="w") is None  # the kept writer is left out: scanned again (cached, then listed)
        assert scanned[2:] == [False, True]
        identity.SCANS.get()[("octo-org/none", False)] = None  # type: ignore[index]
        assert find("octo-org/none", skip="any") is None  # nobody writes it: no scan
        assert len(scanned) == 4
        assert find("octo-org/none", skip="any", fork=True) is writer  # through a fork: its own scan
        assert len(scanned) == 5
        args = (nothing, nothing, nothing, nothing, "octo-org/none")
        # the kept None may stand for a failure of the moment: who must be sure scans again
        assert asyncio.run(identity.keyed_writer(*args, skip="any", sure=True)) is writer
        assert len(scanned) == 6
        assert find("octo-org/none", skip="any") is writer  # and the step after it finds the same writer
        assert len(scanned) == 6
    finally:
        identity.SCANS.reset(token)


def test_the_task_owners_primary_record_signs_only_with_a_key_of_its_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """`identity.own_signs`: the primary record signs with its own key, or through a keyed record that signs for its
    account (`signs_for`); a primary record without a key whose account no keyed record signs for does not sign, so a
    write prefers another identity (`_preferred`)."""
    other = identity.Keyed(Identity("w", ORG_A, "org", False, 1, {}), identity.TASK_ORG, 103, "octo-bot")
    signer: list[identity.Keyed] = []

    async def keyed(*_args: Any, listed: bool = False) -> list[identity.Keyed]:
        return [other, *signer]

    async def signs_for(_context: Any, _operation: Any, item: identity.Keyed, account: object) -> bool:
        return item.account == account

    monkeypatch.setattr(identity, "keyed", keyed)
    monkeypatch.setattr(identity, "signs_for", signs_for)
    nothing: Any = None

    def signs(own: identity.Resolved) -> bool:
        return asyncio.run(identity.own_signs(nothing, nothing, nothing, nothing, own))

    own = identity.Resolved("p", ALICE, "user", True, identity.OWN, ALICE, 1, account=101)
    assert signs(identity.Resolved("p", ALICE, "user", True, identity.OWN, ALICE, 1, account=101, keyed=True))
    assert not signs(own)  # only a record of account 103 holds a key
    signer.append(identity.Keyed(Identity("s", ALICE, "user", False, 1, {}), identity.OWN, 101, "octo-user"))
    assert signs(own)


def test_the_commit_pre_check_logs_its_phases_as_a_merge_base_does() -> None:
    """`merge_base.Progress` in a pre-check (no session environment): the commit's phase lines name the operation;
    without a log stream the phases are still noted."""
    lines: list[str] = []
    progress = merge_base.Progress(what="commit", operation_id="op-1", log=lines.append)
    progress.phase("identity")
    progress.phase("export", files=3)
    assert [line.split(" elapsed_ms=")[0] for line in lines] == [
        "runner.github commit_phase operation_id=op-1 phase=identity",
        "runner.github commit_phase operation_id=op-1 phase=export",
    ]
    assert lines[1].endswith(" files=3")
    quiet = merge_base.Progress(what="commit", operation_id="op-2")
    quiet.phase("end")
    assert [entry.split(":")[0] for entry in quiet.phases] == ["end"]


def test_the_line_writer_writes_into_the_daemon_log() -> None:
    """`merge_base.line_writer`: a pre-check logs its phases into the daemon's log stream (FIX-03)."""
    assert merge_base.line_writer(SimpleNamespace()) is None
    stream = io.StringIO()
    write = merge_base.line_writer(SimpleNamespace(log=stream))
    assert write is not None
    write("runner.github commit_phase operation_id=op-1 phase=end elapsed_ms=3")
    assert stream.getvalue() == "runner.github commit_phase operation_id=op-1 phase=end elapsed_ms=3\n"


def test_a_long_commit_list_is_flagged_truncated(store_dsn: str, tmp_path: Path) -> None:
    """GitHub lists at most 250 commits of a pull request and leaves the rest out without saying so."""
    sha = "a" * 40
    item = {"sha": sha, "commit": {"verification": {"verified": True, "reason": "valid"}}}

    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path == f"/repos/{REPO}":  # the repository access of the pre-check
            return httpx.Response(200, json={"html_url": f"https://github.example/{REPO}"})
        assert request.url.path == f"/repos/{REPO}/pulls/7/commits"
        page = int(request.url.params.get("page", "1"))
        following = f'<{MockDouble.url}/repos/{REPO}/pulls/7/commits?page={page + 1}>; rel="next"'
        headers = {} if page == 3 else {"link": following}
        return httpx.Response(200, json=[item] * 100, headers=headers)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(wall=MockDouble.clock, transport=known_user(handle))
        sid = await r.session()
        listed = await r.run(sid, "github.list_commits", {"repo": REPO, "number": 7})
        assert listed.state == "succeeded", listed.answer
        assert listed.result is not None
        assert (len(listed.result["commits"]), listed.result["truncated"]) == (push.MAX_PULL_COMMITS, True)

    run10(store_dsn, MockDouble(), tmp_path, body)


@pytest.mark.parametrize("forks", [True, False])
def test_a_signing_identity_that_writes_through_its_fork_may_write(
    store_dsn: str, start_github: Any, tmp_path: Path, forks: bool
) -> None:
    """A keyed record that may only read the repository writes through its fork (`identity.may_write` with
    `through_fork`, `fork.route` of HOT-33): while the repository allows forks the refusal of a committer without a key
    names it - after the records that write the repository itself - and the resolution never takes it by itself;
    without forks the refusal names what a person can do."""
    data = seeded()
    data["users"][-1]["readonly"] = [REPO]  # octo-bot: the role triage
    data["repositories"][0]["allow_forking"] = forks
    github = start_github(world=data)

    async def body(r: R10) -> None:
        kit = Kit(r)
        unkeyed = kit.hub.add(identity_body(token=TOKEN), owner=ALICE)
        bot = kit.hub.add(bot_body(signing_key=user_signing_key(BOT_SEED)), owner=ALICE)
        sid = await kit.start()
        kit.change(sid, "fork\n")
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": unkeyed})
        assert refused(op) == "identity_unavailable"
        assert op.answer is not None
        step = commit.USE_SIGNER.format(identity=bot, login="octo-bot", repo=REPO) if forks else commit.NO_SIGNER
        assert op.answer["error"]["message"] == commit.NO_KEY + step
        # without a choice the resolution never takes it (`identity._preferred` takes only a record that writes the
        # repository itself): the primary record without a key commits, refused the same way
        op = await r.run(sid, "github.commit", COMMIT)
        assert refused(op) == "identity_unavailable"
        assert op.answer is not None
        assert op.answer["error"]["message"] == commit.NO_KEY + step
        # nothing was written: the fork is created only when an operation with that identity executes (HOT-33)
        assert writes(github.paths()) == []

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_may_write_needs_a_write_right_and_is_kept(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """`identity.may_write`: a record that can write the repository neither itself nor through its fork, or whose
    request fails, may not write; the answer is kept per record version and repository."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        sid = await kit.start()
        bot = kit.hub.add(bot_body(signing_key=user_signing_key(BOT_SEED)), owner=ALICE)
        book = await identity.loaded(kit.env.context)
        op = await r.run(sid, "github.list_identities", {})  # the operation of the acting user
        async with store_session(kit.env.pool) as conn:
            session = await session_records.get(conn, sid)
        found = [item for item in await identity.keyed(kit.env.context, op, session, book) if item.found.id == bot]
        assert len(found) == 1
        assert await identity.may_write(kit.env.context, op, found[0], REPO) is True
        assert await identity.may_write(kit.env.context, op, found[0], "octo-org/hidden") is False
        # `signs_for`: a key lends itself only to its own account, and only when the token is that account's
        assert await identity.signs_for(kit.env.context, op, found[0], 103) is True
        assert await identity.signs_for(kit.env.context, op, found[0], 101) is False
        claimed = identity_body(login="octo-bot", user_id=104, token=BOT_TOKEN, signing_key=user_signing_key(BOT_SEED))
        other = kit.hub.add(claimed, owner=ALICE)
        listed = await identity.keyed(kit.env.context, op, session, book, listed=True)
        [wrong] = [item for item in listed if item.found.id == other]
        assert await identity.signs_for(kit.env.context, op, wrong, 104) is False  # its token is octo-bot's (103)

    run10(store_dsn, github, tmp_path, body)
