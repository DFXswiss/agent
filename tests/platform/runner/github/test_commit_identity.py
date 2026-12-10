"""U-RUN-github (KOR-47): the identity of `github.commit` (ADR-078 sections 4 and 5; 03-api.md section 9) through the
operation pipeline against the GitHub double: author and committer of identities the acting human may use (with
their noreply addresses and one runner time), co-authors as trailers, the identity's own SSH signature over exactly the
commit object GitHub stores (verified by the double, commit ID equal to the git object ID), and every refusal."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from agent_runner.credentials import acting, cache, identities
from agent_runner.credentials.cache import _store
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.github import commit, identity, signing
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.terminal import attached

from ..credentials.identity_kit import ORG_A, IdentityHub, choose, deliver, identity_body, operation_of
from ..credentials.kit import ALICE, BOB, ck, make_record, pid
from ..operations.kit import REQUESTED_AT, TASK, WG
from ..operations.test_typed_turn import Typed
from .conftest import OTHER_TOKEN, REPO, TOKEN, GitHub
from .run10_kit import R10, refused, run10, world

SEED = bytes(range(32))
BOT_SEED = bytes(range(32, 64))
BOT_TOKEN = "double-bot-token"  # not a secret: the double only compares it
WHEN = 1_800_000_000
COMMIT = {"repo": REPO, "branch": "work", "message": "Change."}
OWNER_TRAILER = "Change.\n\nCo-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
"""A company commit without a verified person of the turn names the task owner (alice, `octo-user`)."""


def seeded() -> dict[str, Any]:
    """The RUN-10 world plus a company account `octo-bot` (103) with its signing key and the signing key of
    `octo-user`."""
    data = copy.deepcopy(world())
    data["users"][0]["ssh_signing_keys"] = [signing.public_line(SEED, "agent")]
    data["users"].append(
        {
            "login": "octo-bot",
            "id": 103,
            "name": None,
            "email": None,
            "tokens": [BOT_TOKEN],
            "ssh_signing_keys": [signing.public_line(BOT_SEED, "agent")],
        }
    )
    data["installations"][0]["users"].append("octo-bot")  # the company account reaches the repository too
    return data


def signing_key(seed: bytes = SEED) -> dict[str, Any]:
    return {"alg": "ssh-ed25519", "seed": b64u_encode(seed), "public": signing.public_line(seed, "agent")}


class Kit:
    def __init__(self, r: R10) -> None:
        self.r = r
        self.env = r.ok.env
        self.hub = IdentityHub(self.env.hub).install()

    async def key(self, owner: str, epoch: int = 1) -> None:
        async with session(self.env.pool) as conn:
            await store_scope_key(
                conn, self.env.sync.storage_key, ("cred", owner, epoch), ck(owner, epoch), source="wrap"
            )

    async def legacy(self, owner: str, author: str, body: dict[str, Any]) -> None:
        async with session(self.env.pool) as conn:
            await _store(conn, owner, "github", 1, make_record(body, owner=owner, author=author))
        await self.key(owner)

    async def prompts(self, sid: str, *authors: str) -> None:
        for seq, author in enumerate(authors, start=1):
            await deliver(self.env.pool, author, seq, task_id=TASK, session_id=sid)

    async def checkout(self, sid: str) -> None:
        op = await self.r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer

    def change(self, sid: str) -> None:
        root = self.r.guest.work(sid) / "repos" / "octo-org" / "hello"
        (root / "README.md").write_text(f"changed {uuid7()}\n")


def double_commit(github: GitHub, sha: str) -> Any:
    found: Any = github.double.world.repo("octo-org", "hello")
    return found.objects.commit(sha)


def bot_body(**extra: Any) -> dict[str, Any]:
    """The body of the company account `octo-bot`: a token of an organization acts only as the operator's account
    (`source:"operator"`, ADR-681 section 7), so that is its default; `source=None` leaves the source out (a person's
    token stored as a company account, which no longer acts)."""
    fields = {"source": "operator", **extra}
    return identity_body(
        login="octo-bot", user_id=103, token=BOT_TOKEN, **{k: v for k, v in fields.items() if v is not None}
    )


def test_own_account_with_two_co_authors(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.legacy(BOB, "bob", identity_body(login="other-user", user_id=102, token=OTHER_TOKEN))
        sid = await r.session()
        await kit.prompts(sid, BOB, ALICE)  # alice instructed last: she acts
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "co_authors": [BOB, ALICE]})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        made = double_commit(github, op.result["commit_sha"])
        person = ("octo-user", "101+octo-user@users.noreply.github.com", WHEN)
        assert (made.author.name, made.author.email, made.author.time) == person
        assert (made.committer.name, made.committer.email, made.committer.time) == person
        assert made.message == (
            "Change.\n\n"
            "Co-authored-by: other-user <102+other-user@users.noreply.github.com>\n"
            "Co-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
        )
        assert made.signature is not None  # FIX-03: signed with the acting identity's key
        registration = r.ok.hub.requests[-1]
        assert registration["triggered_by"] == ALICE
        assert registration["github_identity"] == op.checked["data"]["github_identity"]  # type: ignore[index]
        assert TOKEN not in str(op.checked)

    run10(store_dsn, github, tmp_path, body)


def test_a_company_account_commits_signs_names_the_person_and_opens_the_pull_request(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-113 section 3: the company account is author and committer, signs with its own key, the person who gave the
    instruction is the first co-author (once), and the same account pushes and opens the pull request; the
    registrations name the account and the person."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await kit.legacy(BOB, "bob", identity_body(login="other-user", user_id=102, token=OTHER_TOKEN))
        sid = await r.session()
        await kit.prompts(sid, BOB, ALICE)  # alice instructed last: she acts
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": bot, "co_authors": [BOB, ALICE]})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        made = double_commit(github, sha)
        company = signing.Person("octo-bot", "103+octo-bot@users.noreply.github.com", WHEN)
        assert (made.author.name, made.author.email) == (company.name, company.email)
        assert (made.committer.name, made.committer.email) == (company.name, company.email)
        message = (
            "Change.\n\n"
            "Co-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
            "Co-authored-by: other-user <102+other-user@users.noreply.github.com>\n"
        )
        assert made.message == message
        text = signing.commit_text(made.tree, list(made.parents), company, company, message)
        assert signing.signed_commit_id(text, made.signature) == sha
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        registration = r.ok.hub.requests[-1]
        assert (registration["github_identity"], registration["triggered_by"]) == (bot, ALICE)
        assert BOT_TOKEN not in str(op.checked)
        push = {"repo": REPO, "branch": "work", "commit_sha": sha, "github_identity": bot}
        pushed = await r.run(sid, "github.push", push)
        assert pushed.state == "succeeded", pushed.answer
        pull = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": "Changes it."}
        pull["github_identity"] = bot
        opened = await r.run(sid, "github.create_pull_request", pull)
        assert opened.state == "succeeded", opened.answer
        assert opened.result is not None
        found: Any = github.double.world.repo("octo-org", "hello")
        assert found.pulls[opened.result["number"]].user == "octo-bot"
        assert (r.ok.hub.requests[-1]["github_identity"], r.ok.hub.requests[-1]["triggered_by"]) == (bot, ALICE)

    run10(store_dsn, github, tmp_path, body)


def test_a_typed_turn_names_the_task_owner_never_its_writer_as_co_author(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-636 point 5: the writer of a typed turn is the person attached when the journal arrived, a guess for the
    audit; a `Co-authored-by` trailer stays on GitHub for good, so a company commit of a typed turn names the task
    owner, whose agent the session is (a human trailer, ADR-113 section 5), never the writer, and the writer is no
    person a commit may name unless a delivered prompt of theirs made them an instructor."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await kit.legacy(BOB, "bob", identity_body(login="other-user", user_id=102, token=OTHER_TOKEN))
        sid = await r.session()
        await kit.checkout(sid)
        kit.change(sid)
        typed = Typed(r.ok, sid)
        with attached.writing(sid, BOB):  # bob's window, paired with `write`: bob is the writer of the typed turn
            await typed.typed()
            named = await r.run(sid, "github.commit", {**COMMIT, "github_identity": bot, "co_authors": [BOB]})
            op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": bot})
        assert refused(named) == "identity_forbidden"  # bob gave no prompt of the task
        assert (op.state, op.actor_id) == ("succeeded", BOB), op.answer
        assert op.result is not None
        assert double_commit(github, op.result["commit_sha"]).message == OWNER_TRAILER  # the owner, not bob
        assert r.ok.hub.requests[-1]["triggered_by"] == BOB  # the audit still names the writer

    run10(store_dsn, github, tmp_path, body)


def test_an_operation_of_a_typed_turn_keeps_that_turn_when_it_is_checked_in_a_later_one(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-636 point 5, migration `20261210131327_operation_actor_typed`: whether the turn was typed is stamped with the
    operation at its receipt; a commit of a typed turn checked only after the next delivered prompt's turn began (a held
    one is checked again later) still names the task owner, not the writer."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await kit.legacy(BOB, "bob", identity_body(login="other-user", user_id=102, token=OTHER_TOKEN))
        sid = await r.session()
        await kit.checkout(sid)
        kit.change(sid)
        typed = Typed(r.ok, sid)
        op_id = uuid7()
        with attached.writing(sid, BOB):
            await typed.typed()
            await typed.journal(
                "operation.request",
                {
                    "pending_id": uuid7(),
                    "operation_id": op_id,
                    "type": "github.commit",
                    "params": {**COMMIT, "github_identity": bot},
                    "requested_at": REQUESTED_AT,
                    "local_check": "passed",
                },
            )
        assert (await r.ok.op(op_id)).actor_typed is True
        # the next turn: alice's delivered prompt, no typed text
        prompt = await deliver(r.ok.env.pool, ALICE, 1, task_id=TASK, session_id=sid)
        await typed.journal("session.state", {"state": "idle", "at": REQUESTED_AT})
        await typed.journal("session.state", {"state": "prompt_accepted", "prompt_id": prompt, "at": REQUESTED_AT})
        async with r.ok.env.pool.connection() as conn:
            assert await acting.typed_turn(conn, sid) is False
        await r.ok.pipeline.process(op_id)
        op = await r.ok.op(op_id)
        assert (op.state, op.actor_id) == ("succeeded", BOB), op.answer
        assert op.result is not None
        assert double_commit(github, op.result["commit_sha"]).message == OWNER_TRAILER  # bob is not named

    run10(store_dsn, github, tmp_path, body)


def test_a_company_record_without_key_is_signed_by_another_record_of_the_account(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-113 section 3 with FIX-02: the enabled company record holds no key; another record of the same GitHub
    account holds one and is not enabled for the workgroup - its key signs (the owner is checked, not the record's
    enablement), and the commit stays the company's with the person as co-author."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        plain_bot = kit.hub.add(bot_body(), owner=ORG_A, kind="org")
        keyed_bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        sid = await r.session()
        await choose(kit.env.pool, enabled=[(plain_bot, WG)], session_id=sid, task_id=TASK)
        await kit.prompts(sid, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": plain_bot})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.checked is not None
        sha = op.result["commit_sha"]
        made = double_commit(github, sha)
        assert (made.author.name, made.committer.name) == ("octo-bot", "octo-bot")
        assert made.message == "Change.\n\nCo-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        assert op.checked["data"]["commit"]["signer"]["github_identity"] == keyed_bot
        # the record that is not enabled for the workgroup still cannot act itself
        kit.change(sid)
        refused_op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": keyed_bot})
        assert refused(refused_op) == "identity_forbidden"

    run10(store_dsn, github, tmp_path, body)


def test_the_operators_fallback_commits_as_before_and_other_records_stay_company_accounts(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-113 section 2: a person without an own account acts through the operator's account (E-06; here the operator's
    organization is the task's and the record is not enabled for the workgroup); its commit needs no co-author. Without
    a key it is refused (FIX-03), and unsigned only where the workgroup allows it on request. A person's token stored
    as a record of that organization cannot act (not enabled: forbidden; ADR-681 section 7: it never acts); a keyed
    record with the operator's token, enabled and named for the commit, is a company account: signed, and without a
    co-author line, since the person has no own account to name - the commit is never refused for that."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        kit.env.context.config.operator_github_org = ORG_A
        await cache.purge(kit.env.context, ALICE, "github")  # alice has no own account
        operator = kit.hub.add(bot_body(source="operator"), owner=ORG_A, kind="org")
        other = kit.hub.add(bot_body(source=None), owner=ORG_A, kind="org")  # a person's token, not the operator's
        await identities.sync_owner(kit.env.context, ORG_A)
        sid = await r.session()
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        await kit.prompts(sid, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        # a record of the organization without the operator's token and not enabled here cannot act at all
        hidden = await r.run(sid, "github.commit", {**COMMIT, "github_identity": other})
        assert refused(hidden) == "identity_forbidden"
        await choose(kit.env.pool, enabled=[(other, WG)], session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.commit", COMMIT)
        assert refused(op) == "identity_unavailable"  # FIX-03: no key of the account, never silently unsigned
        await r.ok.settings([REPO], unsigned_commits=True)
        op = await r.run(sid, "github.commit", {**COMMIT, "signing": "none"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.checked is not None
        assert op.checked["data"]["github_identity"] == operator
        made = double_commit(github, op.result["commit_sha"])
        assert (made.author.name, made.committer.name, made.message) == ("octo-bot", "octo-bot", "Change.")
        assert made.signature is None
        keyed = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await choose(kit.env.pool, enabled=[(other, WG), (keyed, WG)], session_id=sid, task_id=TASK)
        kit.change(sid)
        named = await r.run(sid, "github.commit", {**COMMIT, "github_identity": keyed})
        assert named.state == "succeeded", named.answer
        assert named.result is not None
        made = double_commit(github, named.result["commit_sha"])
        assert (made.author.name, made.committer.name, made.message) == ("octo-bot", "octo-bot", "Change.")
        assert made.signature is not None

    run10(store_dsn, github, tmp_path, body)


def test_a_company_commit_of_a_person_whose_own_account_is_the_company_account(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The person who gave the instruction has an own account, but it is the same GitHub account as the company account
    (the operator's case: own account and company account are one GitHub account). The commit is the company
    account's, signed, and names nobody twice: no co-author line, never a refusal."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        await kit.legacy(ALICE, "alice", bot_body())  # alice's own primary account is octo-bot as well
        sid = await r.session()
        await kit.prompts(sid, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": bot})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        made = double_commit(github, sha)
        assert (made.author.name, made.committer.name, made.message) == ("octo-bot", "octo-bot", "Change.")
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        assert op.checked is not None
        assert op.checked["data"]["commit"]["co_authors"] == []

    run10(store_dsn, github, tmp_path, body)


def test_a_signing_key_signs_exactly_the_commit_github_stores(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ALICE)
        keyed = kit.hub.add(identity_body(signing_key=signing_key()), owner=ALICE)
        sid = await r.session()
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": keyed})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        made = double_commit(github, sha)
        assert made.signature is not None
        person = signing.Person("octo-user", "101+octo-user@users.noreply.github.com", WHEN)
        text = signing.commit_text(made.tree, list(made.parents), person, person, "Change.")
        assert signing.signed_commit_id(text, made.signature) == sha  # GitHub's ID is the git object ID
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        # `none` is refused while the workgroup does not allow unsigned commits (FIX-03); allowed, it leaves the
        # commit unsigned although the identity has a key
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": keyed, "signing": "none"})
        assert refused(op) == "identity_forbidden"
        await r.ok.settings([REPO], unsigned_commits=True)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": keyed, "signing": "none"})
        assert op.result is not None
        assert double_commit(github, op.result["commit_sha"]).signature is None

    run10(store_dsn, github, tmp_path, body)


def test_a_key_of_the_same_account_signs_when_the_committer_record_has_none(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """FIX-02: the acting identity (the own primary record) holds no key, a company record of the same GitHub account
    does: the commit is signed with that key and GitHub verifies it. A key of another account is never used - without
    a key of the account the commit is refused (FIX-03) - and `signing: none` still turns signing off where the
    workgroup allows it."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        other = bot_body(signing_key=signing_key())  # an organization's token acts as the operator's (ADR-681 §7)
        bot = kit.hub.add(other, owner=ORG_A, kind="org")
        # claims the committer's account, but its token is another account's at GitHub (`identity.check_account`)
        claimed = identity_body(user_id=101, token=BOT_TOKEN, signing_key=signing_key(), source="operator")
        kit.hub.add(claimed, owner=ORG_A, kind="org")
        # a person's token stored as a company record of the same account, with a key, lends none (ADR-681 section 7)
        kit.hub.add(identity_body(signing_key=signing_key()), owner=ORG_A, kind="org")
        sid = await r.session()
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)  # octo-bot may not act: no preference
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", COMMIT)
        assert refused(op) == "identity_unavailable"  # only another account and a person's token: refused, not unsigned
        keyed = kit.hub.add(identity_body(signing_key=signing_key(), source="operator"), owner=ORG_A, kind="org")
        kit.change(sid)
        op = await r.run(sid, "github.commit", COMMIT)
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        made = double_commit(github, sha)
        assert made.signature is not None
        assert (made.committer.name, made.author.name) == ("octo-user", "octo-user")
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        assert op.checked is not None
        assert op.checked["data"]["commit"]["signer"]["github_identity"] == keyed
        # at execution the signer record is opened again: one that names another account now never signs
        signer = op.checked["data"]["commit"]["signer"]
        assert op.checked["data"]["commit"]["account"] == 101
        nothing: Any = None
        ctx = OperationContext(r.ok.env.context, op, nothing, {}, {}, 1, None)
        assert await commit.signing_seed(ctx, signer, 101) == SEED
        with pytest.raises(OperationFailed) as changed:
            await commit.signing_seed(ctx, {**signer, "github_identity": bot}, 101)
        assert changed.value.code == "identity_unavailable"
        kit.change(sid)  # the key is cached now: found without listing at the hub again
        op = await r.run(sid, "github.commit", COMMIT)
        assert op.result is not None
        assert double_commit(github, op.result["commit_sha"]).signature is not None
        kit.change(sid)
        await r.ok.settings([REPO], unsigned_commits=True)
        op = await r.run(sid, "github.commit", {**COMMIT, "signing": "none"})
        assert op.result is not None
        assert double_commit(github, op.result["commit_sha"]).signature is None

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_the_own_primary_key_signs_for_a_named_record_of_the_same_account(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """FIX-02: the named committer (a company record of the account) holds no key, the acting user's own primary record
    of the same account does: that key signs. A company committer makes it a company commit (ADR-113 section 3), so the
    person who gave the instruction is named as co-author."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        await kit.legacy(ALICE, "alice", identity_body(token=TOKEN, signing_key=signing_key()))
        unkeyed = kit.hub.add(identity_body(source="operator"), owner=ORG_A, kind="org")
        sid = await r.session()
        await kit.prompts(sid, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "committer": unkeyed})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        sha = op.result["commit_sha"]
        verification = github.double.world.repo("octo-org", "hello").verification(sha)
        assert (verification.verified, verification.reason) == (True, "valid")
        assert op.checked is not None
        assert op.checked["data"]["commit"]["signer"]["identity_primary"] is True

    run10(store_dsn, github, tmp_path, body)


def test_every_refusal_of_the_commit_identity(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        await kit.key(BOB)
        bobs = kit.hub.add(identity_body(login="other-user", user_id=102), owner=BOB, author="bob")
        no_login = kit.hub.add({"token": BOT_TOKEN}, owner=ORG_A, kind="org")
        no_key = kit.hub.add(identity_body(), owner=ORG_A, kind="org", epoch=7)
        by_member = kit.hub.add(identity_body(), owner=ORG_A, kind="org", author="bob")
        kit.hub.refusals[pid("hidden")] = (403, {"error": "forbidden"})
        keyed_bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        plain_bot = kit.hub.add(bot_body(), owner=ORG_A, kind="org")
        person_token = kit.hub.add(bot_body(source=None), owner=ORG_A, kind="org")  # no company account (ADR-681)
        await kit.key(ALICE)
        second = kit.hub.add(identity_body(token=TOKEN), owner=ALICE)
        sid = await r.session()
        await kit.prompts(sid, BOB, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        cases: list[tuple[dict[str, Any], str, str | None]] = [
            ({"author": bobs}, "identity_forbidden", None),  # another person's personal account
            ({"committer": pid("hidden")}, "identity_forbidden", None),
            ({"committer": pid("gone")}, "identity_unavailable", None),
            ({"author": by_member}, "identity_unavailable", None),
            ({"author": no_login}, "identity_unavailable", None),
            ({"author": person_token}, "identity_unavailable", commit.UNAVAILABLE),  # a person's token as company
            ({"committer": no_key}, "identity_unavailable", None),
            ({"co_authors": [pid("zed")]}, "identity_forbidden", None),  # never instructed the task
            ({"co_authors": [BOB]}, "identity_unavailable", commit.NO_COAUTHOR),  # no own primary identity here
            # FIX-03: unsigned only where the workgroup allows it (the refusal names the identity to use)
            ({"signing": "none"}, "identity_forbidden", commit.UNSIGNED_POLICY),
            # a company account (ADR-113 section 3): author and committer the same record, always signed
            ({"github_identity": keyed_bot, "author": second}, "identity_forbidden", commit.COMPANY_SAME),
            ({"author": keyed_bot}, "identity_forbidden", commit.COMPANY_SAME),
            ({"github_identity": keyed_bot, "signing": "none"}, "identity_forbidden", commit.COMPANY_SIGNED),
            # FIX-02: the key of another record of the same account signs a company commit too
            ({"github_identity": plain_bot, "signing": "none"}, "identity_forbidden", commit.COMPANY_SIGNED),
            ({"github_identity": keyed_bot, "co_authors": [BOB]}, "identity_unavailable", commit.NO_COAUTHOR),
        ]
        for extra, code, message in cases:
            op = await r.run(sid, "github.commit", {**COMMIT, **extra})
            assert refused(op) == code, extra
            if message is not None:
                assert op.answer is not None
                assert op.answer["error"]["message"].startswith(message), extra
        # the person who gave the instruction has no own GitHub account: the company commit goes on without naming
        # that person (never a refusal for it); a co-author the session names explicitly still needs an own account
        other = await r.ok.session(2, actor=BOB)  # bob gave the instruction of this turn
        for seq, author in ((3, ALICE), (4, BOB)):
            await deliver(kit.env.pool, author, seq, task_id=TASK, session_id=other)
        checked_out = await r.run(other, "github.checkout", {"repo": REPO, "github_identity": keyed_bot})
        assert checked_out.state == "succeeded", checked_out.answer  # bob acts, with the company account
        kit.change(other)
        op = await r.run(other, "github.commit", {**COMMIT, "github_identity": keyed_bot, "co_authors": [BOB]})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        made = double_commit(github, op.result["commit_sha"])
        assert (made.committer.name, made.message) == ("octo-bot", "Change.")
        # free text is refused by the formal checks; a trailer in the message too
        op = await r.run(sid, "github.commit", {**COMMIT, "author": "Octo <octo@example.com>"})
        assert refused(op) == "params_invalid"
        op = await r.run(sid, "github.commit", {**COMMIT, "message": "Fix.\n\nCo-authored-by: A Tool <t@example.com>"})
        assert refused(op) == "params_invalid"
        assert op.answer is not None
        assert op.answer["error"]["pointers"] == ["/params/message"]
        # every refused commit stopped before GitHub: the only commit created is bob's company commit
        assert len([path for path in github.paths() if "git/commits" in path and path.startswith("POST")]) == 1

    run10(store_dsn, github, tmp_path, body)


def test_another_persons_author_raises_the_alarm_and_a_company_record_not_enabled_does_not(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-628: another person's own account as author is refused with the existing message and counted; a company
    record the task owner may not use (not enabled for the workgroup, ADR-113) is refused as before, without alarm."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        await kit.key(BOB)
        await kit.key(ALICE)
        bobs = kit.hub.add(identity_body(login="other-user", user_id=102), owner=BOB, author="bob")
        enabled_bot = kit.hub.add(bot_body(signing_key=signing_key(BOT_SEED)), owner=ORG_A, kind="org")
        hidden_bot = kit.hub.add(bot_body(), owner=ORG_A, kind="org")
        sid = await r.session()
        await kit.prompts(sid, BOB, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        before = identity.foreign_counts(kit.env.context).total
        op = await r.run(sid, "github.commit", {**COMMIT, "author": bobs})
        assert refused(op) == "identity_forbidden"
        assert op.answer is not None
        assert op.answer["error"]["message"] == identity.FORBIDDEN
        assert identity.foreign_counts(kit.env.context).total == before + 1
        await choose(kit.env.pool, enabled=[(enabled_bot, WG)])
        op = await r.run(sid, "github.commit", {**COMMIT, "committer": hidden_bot})
        assert refused(op) == "identity_forbidden"
        assert identity.foreign_counts(kit.env.context).total == before + 1  # no other person's account: no alarm
        assert [path for path in github.paths() if "git/commits" in path and path.startswith("POST")] == []

    run10(store_dsn, github, tmp_path, body)


def test_a_company_account_without_any_key_is_refused(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """ADR-113 section 3: no record of the company account holds a signing key, so the commit cannot be signed."""
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ORG_A)
        plain_bot = kit.hub.add(bot_body(), owner=ORG_A, kind="org")
        await kit.key(ALICE)
        kit.hub.add(identity_body(token=TOKEN), owner=ALICE)
        sid = await r.session()
        await kit.prompts(sid, ALICE)
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": plain_bot})
        assert refused(op) == "identity_unavailable"
        assert op.answer is not None
        assert op.answer["error"]["message"] == commit.COMPANY_NO_KEY + commit.NO_SIGNER
        assert [path for path in github.paths() if "git/commits" in path and path.startswith("POST")] == []

    run10(store_dsn, github, tmp_path, body)


# --- the pieces -------------------------------------------------------------------------------------------------


def _person(record: str, kind: str, *, operator: bool = False) -> dict[str, Any]:
    return {"data": {"github_identity": record, "identity_kind": kind}, "operator": operator}


def test_only_the_operators_fallback_escapes_the_company_rule() -> None:
    """ADR-113 sections 2 and 3: a company record makes a company commit (same record, signed); the operator's account
    as the E-06 fallback (`operator`: usable only as `operator` and holding the operator's token) does not - its person
    has no own account to name - and neither does a personal record."""
    company, operator = _person("c", "org"), _person("o", "org", operator=True)
    own = _person("u", "user")
    assert commit._company(company, company, None) is True
    assert commit._company(operator, operator, None) is False
    assert commit._company(operator, operator, "none") is False  # its signing stays the committer's choice
    assert commit._company(own, own, "none") is False
    for author, committer in ((own, company), (company, operator), (operator, company)):
        with pytest.raises(CheckFailed) as mixed:
            commit._company(author, committer, None)
        assert mixed.value.message == commit.COMPANY_SAME
    with pytest.raises(CheckFailed) as unsigned:
        commit._company(company, company, "none")
    assert unsigned.value.message == commit.COMPANY_SIGNED


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Fix.", "Fix.\n\nCo-authored-by: a <1+a@x>\nCo-authored-by: b <2+b@x>\n"),
        ("Fix.\n", "Fix.\n\nCo-authored-by: a <1+a@x>\nCo-authored-by: b <2+b@x>\n"),
    ],
)
def test_full_message_puts_the_trailers_after_one_blank_line(message: str, expected: str) -> None:
    people = [{"name": "a", "email": "1+a@x"}, {"name": "b", "email": "2+b@x"}]
    assert commit.full_message(message, people) == expected
    assert commit.full_message(message, []) == message


def test_a_signing_key_that_is_gone_at_execution_is_identity_unavailable(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=seeded())

    async def body(r: R10) -> None:
        kit = Kit(r)
        await kit.key(ALICE)
        plain = kit.hub.add(identity_body(), owner=ALICE)
        broken = kit.hub.add(identity_body(signing_key={**signing_key(), "seed": "short"}), owner=ALICE)
        for record_id in (plain, broken, pid("gone")):
            signer = {"github_identity": record_id, "identity_owner": ALICE, "identity_primary": False}
            nothing: Any = None
            ctx = OperationContext(r.ok.env.context, operation_of(ALICE, "github.commit"), nothing, {}, {}, 1, None)
            with pytest.raises(OperationFailed) as failed:
                await commit.signing_seed(ctx, signer, 101)
            assert failed.value.code == "identity_unavailable"

    run10(store_dsn, github, tmp_path, body)
