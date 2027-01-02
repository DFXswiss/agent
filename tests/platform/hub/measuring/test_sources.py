"""The source of the VMs of the measuring runs (`agent_hub.measuring.sources`, ADR-2852 point 19): the device asks for
it once its VM is there, the job fetches the links, and only that device gets them, while they are fresh. The scene is
that of the placed VMs (`test_place.py`)."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.tokens import HubTokens
from agent_hub.measuring import read, rules, sources
from agent_hub.measuring.sources import Commit, SourceReader
from agent_hub.measuring.writer import NotWritten
from agent_hub.merging import jobs as merging_jobs
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.dfx_app import support as app
from tests.platform.hub.dfx_app import test_further as further
from tests.platform.hub.measuring.support import heard
from tests.platform.hub.measuring.test_place import (
    CORE,
    HEAD,
    OTHER,
    UNIT,
    end,
    host,
    later,
    line,
    placed,
    run_of,
    scene,
    start,
    vm,
)
from tests.platform.hub.orgs.support import Actor

__all__ = ["scene"]
BACK = "b" * 40
SIGNED = "https://codeload.github.com/invented-org/{}/legacy.tar.gz/{}?token=signed-{}"


class Reader:
    """GitHub's links, each a new one; `errors` has what is raised instead for the repository of a folder."""

    def __init__(self) -> None:
        self.asked: list[Commit] = []
        self.errors: dict[str, Exception] = {}

    def link(self, commit: Commit) -> str:
        self.asked.append(commit)
        if commit.folder in self.errors:
            raise self.errors[commit.folder]
        return SIGNED.format(commit.folder, commit.head, len(self.asked))


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Reader:
    reader = Reader()
    monkeypatch.setattr(sources, "SOURCE", [reader])
    return reader


def ask(scene: Moves, device: Actor, job: dict[str, Any], claim: str) -> dict[str, Any]:
    path = f"/v1/device/measuring-jobs/{job['job_id']}/start"
    body = {"placement": job["placement"], "claim": claim, "sources": True}
    response = scene.fleet.client(device).post(path, json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["order"] is None
    return dict(answer["sources"])


def running(scene: Moves) -> tuple[Actor, dict[str, Any], str]:
    """The only placed VM, started by its device: the device, the job and the claim."""
    assert placed(scene) == 1
    device, job = host(scene)
    claim = uuid7()
    assert start(scene, device, job, claim) is not None
    return device, job, claim


def beside(scene: Moves, run: UUID) -> UUID:
    """The run needs a repository the hub knows by its alias as well; its ID."""
    repo = UUID(uuid7())
    scene.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, listed_at) VALUES (%s, %s, %s, 'back', %s)",
        repo,
        scene.desk.org,
        "invented-org/private",
        scene.now(),
    )
    scene.desk.execute(
        "UPDATE hub.measuring_run SET beside = %s::uuid[], beside_heads = %s WHERE id = %s", [repo], [BACK], run
    )
    return repo


def fetched(scene: Moves) -> int:
    return sources.fetch_waiting(scene.context)


def test_a_vm_gets_the_links_of_its_commit_and_of_those_beside_it(scene: Moves, github: Reader) -> None:
    beside(scene, run_of(scene, vm(4, UNIT)))
    device, job, claim = running(scene)
    assert fetched(scene) == 0  # nobody waits
    waiting = {"state": "waiting", "links": []}
    assert [ask(scene, device, job, claim) for _ in range(2)] == [waiting] * 2
    assert fetched(scene) == 1
    found = ask(scene, device, job, claim)
    links = [(None, SIGNED.format("core", HEAD, 1)), ("back", SIGNED.format("back", BACK, 2))]
    assert found == {"state": "ready", "links": [{"folder": folder, "url": url} for folder, url in links]}
    assert ask(scene, device, job, claim) == found  # its answer was lost
    assert [(commit.org, commit.name) for commit in github.asked] == [
        (scene.desk.org, CORE),
        (scene.desk.org, "invented-org/private"),
    ]
    assert fetched(scene) == 0


def test_only_the_device_that_started_the_vm_gets_its_links(scene: Moves, github: Reader) -> None:
    run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    other = scene.room if device is scene.short else scene.short
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    gone = {"state": "gone", "links": []}
    assert ask(scene, other, job, claim) == gone
    assert ask(scene, device, job, uuid7()) == gone
    assert ask(scene, device, {**job, "placement": 2}, claim) == gone
    assert end(scene, device, job, rows=[line(UNIT)])
    assert ask(scene, device, job, claim) == gone


def test_an_old_link_is_emptied_and_fetched_anew(scene: Moves, github: Reader) -> None:
    run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    [first] = ask(scene, device, job, claim)["links"]
    later(scene, sources.FRESH)
    assert fetched(scene) == 0
    assert scene.desk.rows("SELECT links FROM hub.measuring_source") == [(None,)]
    assert ask(scene, device, job, claim)["state"] == "waiting"
    assert fetched(scene) == 1
    [second] = ask(scene, device, job, claim)["links"]
    assert first["url"] != second["url"]


def test_an_old_link_is_not_given_before_the_job_empties_it(scene: Moves, github: Reader) -> None:
    run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    later(scene, sources.FRESH)
    assert ask(scene, device, job, claim) == {"state": "waiting", "links": []}


def test_no_link_reaches_the_history_or_a_log(scene: Moves, github: Reader, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="agent_hub.measuring")
    run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    later(scene, sources.FRESH)
    ask(scene, device, job, claim)
    kept = scene.desk.rows("SELECT * FROM hub.row_history WHERE table_name = 'measuring_source'")
    assert kept
    assert "signed-" not in json.dumps(kept, default=str)
    assert "signed-" not in caplog.text


VM = tuple[Actor, dict[str, Any], str]


def both(scene: Moves) -> tuple[VM, VM]:
    """The two placed VMs, one per device, each started and waiting for its source."""
    assert placed(scene) == 2
    found = []
    for device in (scene.short, scene.room):
        [job] = scene.state(device)["measuring"]
        claim = uuid7()
        assert start(scene, device, job, claim) is not None
        assert ask(scene, device, job, claim)["state"] == "waiting"
        found.append((device, job, claim))
    return found[0], found[1]


def kept(scene: Moves, run: UUID) -> tuple[Any, ...]:
    """What the hub keeps of a run: its state and reason, and whose source it lacks and why."""
    rows = scene.desk.rows("SELECT state, reason, lacks, lacks_why FROM hub.measuring_run WHERE id = %s", run)
    return tuple(rows[0])


@pytest.mark.parametrize("error", [NotWritten("source_http_500"), DfxAppError("rate_limited", 403)])
def test_a_failure_that_may_pass_is_asked_for_again_until_the_vm_gives_up(
    scene: Moves, github: Reader, error: Exception
) -> None:
    run = run_of(scene, vm(4, UNIT), vm(4, OTHER))
    vms = both(scene)
    github.errors = {"core": error}
    assert fetched(scene) == 0
    assert len(github.asked) == 1  # one question for two VMs that need the same commit
    later(scene, sources.GIVE_UP)
    assert [ask(scene, *each) for each in vms] == [{"state": "gone", "links": []}] * 2
    later(scene, sources.GIVE_UP)
    assert fetched(scene) == 0
    assert scene.desk.rows("SELECT DISTINCT wanted FROM hub.measuring_source") == [(False,)]
    assert kept(scene, run) == ("measuring", None, None, None)


ENDS = (
    *("repository_unknown", "source_http_301", "source_http_308", "source_http_404", "source_http_410"),
    *("source_http_451", "not_permitted", "not_granted", "permission_missing", "org_not_bound", "identity_mismatch"),
    *("installation_unbound", "installation_ambiguous", "installation_mismatch", "installation_missing"),
    "installation_suspended",
)
WAITS = (
    *("source_refused", "source_http_200", "source_http_302", "source_http_307", "source_http_403", "source_http_429"),
    *("source_http_500", "source_http_503", "rate_limited", "throttled", "timeout", "unreachable", "unavailable"),
    *("invalid_answer", "unauthorized", "forbidden", "refused", "token_refused", "scope_mismatch", "scope_unknown"),
    *("unverified", "binding_unavailable", "repo_outside_account", "not_configured", "a_code_of_tomorrow"),
    "identity_unclear",
)


def test_every_code_that_ends_a_run_is_named_here() -> None:
    assert set(ENDS) == sources.LASTING
    assert not sources.LASTING & set(WAITS)


@pytest.mark.parametrize("code", ENDS)
def test_a_code_that_stays_ends_the_run_at_the_first_answer(scene: Moves, github: Reader, code: str) -> None:
    run = run_of(scene, vm(4, UNIT))
    ask(scene, *running(scene))
    github.errors = {"core": NotWritten(code)}
    assert fetched(scene) == 0
    [(repo,)] = scene.desk.rows("SELECT repo_id FROM hub.measuring_run WHERE id = %s", run)
    assert kept(scene, run) == ("failed", rules.SOURCE_MISSING, repo, code)


def test_every_other_code_leaves_the_vm_waiting(scene: Moves, github: Reader) -> None:
    run = run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    for code in WAITS:
        github.errors = {"core": NotWritten(code)}
        assert fetched(scene) == 0
        assert ask(scene, device, job, claim)["state"] == "waiting", code
        assert kept(scene, run) == ("measuring", None, None, None), code
    assert len(github.asked) == len(WAITS)
    github.errors = {}
    assert fetched(scene) == 1
    assert ask(scene, device, job, claim)["state"] == "ready"


def test_a_repository_that_is_gone_ends_the_run_at_the_first_failure(
    scene: Moves, github: Reader, migrated_db: HubDatabase
) -> None:
    """No VM holds a place for it any more, none is placed again, and the page reads which repository it was."""
    run = run_of(scene, vm(4, UNIT), vm(4, OTHER), vm(4, ("test-results", "third")))
    lacks = beside(scene, run)
    vms = both(scene)
    github.errors = {"back": NotWritten("source_http_404")}
    with heard(migrated_db.writer_url) as frames:
        assert fetched(scene) == 0
        told = [item.data for item in frames.items() if item.frame == "pulls"]
    assert told == [{"org_id": scene.desk.org, "measuring": True}]
    assert [commit.folder for commit in github.asked] == ["core", "back"]
    assert kept(scene, run) == ("failed", rules.SOURCE_MISSING, lacks, "source_http_404")
    assert scene.desk.rows("SELECT state, reason FROM hub.measuring_job") == [("unfinished", rules.SOURCE_MISSING)] * 3
    for device, job, claim in vms:
        assert ask(scene, device, job, claim) == {"state": "gone", "links": []}
        assert scene.state(device)["measuring"] == []
    assert (placed(scene), fetched(scene), len(github.asked)) == (0, 0, 2)
    with transaction(scene.context.pool) as connection:
        [shown], _next = read.runs(connection, UUID(scene.desk.org), None)
    assert shown["lacks"] == {"repo": "invented-org/private", "alias": "back", "reason": "source_http_404"}


def test_a_vm_that_has_its_source_goes_on_and_its_results_are_entered(scene: Moves, github: Reader) -> None:
    """The repository is renamed while the run is under way: the links given before still hold."""
    run = run_of(scene, vm(4, UNIT))
    lacks = beside(scene, run)
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    scene.desk.execute(
        "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds, waits_since)"
        " VALUES (%s, %s, %s, 'test', 'waiting', 4, 50, %s)",
        uuid7(),
        scene.desk.org,
        run,
        scene.now(),
    )
    assert placed(scene) == 1
    other = scene.room if device is scene.short else scene.short
    [second] = scene.state(other)["measuring"]
    late = uuid7()
    assert start(scene, other, second, late) is not None
    ask(scene, other, second, late)
    github.errors = {"back": NotWritten("source_http_404")}
    assert fetched(scene) == 0
    assert ask(scene, other, second, late)["state"] == "gone"
    assert ask(scene, device, job, claim)["state"] == "ready"
    assert kept(scene, run) == ("measuring", None, lacks, "source_http_404")
    assert end(scene, device, job, rows=[line(UNIT)])
    device, job, claim = running(scene)  # the VM that enters the results needs no other repository
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    assert end(scene, device, job)
    assert placed(scene) == 0
    assert kept(scene, run) == ("publishing", None, lacks, "source_http_404")


def test_the_results_of_a_run_whose_own_commit_is_gone_are_not_entered(scene: Moves, github: Reader) -> None:
    run = run_of(scene, vm(4, UNIT))
    device, job, _claim = running(scene)
    assert end(scene, device, job, rows=[line(UNIT)])
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    github.errors = {"core": DfxAppError("installation_suspended", 403)}
    assert fetched(scene) == 0
    [(repo,)] = scene.desk.rows("SELECT repo_id FROM hub.measuring_run WHERE id = %s", run)
    assert kept(scene, run) == ("failed", rules.SOURCE_MISSING, repo, "installation_suspended")
    assert placed(scene) == 0


def test_the_vm_that_enters_the_results_needs_the_commit_alone(scene: Moves, github: Reader) -> None:
    beside(scene, run_of(scene, vm(4, UNIT)))
    device, job, _claim = running(scene)
    assert end(scene, device, job, rows=[line(UNIT)])
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 1
    assert [link["folder"] for link in ask(scene, device, job, claim)["links"]] == [None]
    assert [commit.folder for commit in github.asked] == ["core"]


# -- GitHub ----------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


COMMIT = Commit(app.TENANT, "DFXswiss/fixture-api", "api", HEAD)
NAME = "dfxswiss/fixture-api"
TARBALL = f"/repos/DFXswiss/fixture-api/tarball/{HEAD}"
LINK = f"https://codeload.github.com/DFXswiss/fixture-api/legacy.tar.gz/{HEAD}?token=signed"


def read_list(scope: github_access.Scope, *names: str) -> None:
    """The hub reads the organization's list, which has these repositories."""
    rows = [(name,) for name in names]
    scope.refresh(SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=lambda: rows)))


def scope_of(*reached: str, partial: bool = False) -> github_access.Scope:
    """A scope after GitHub's answer, before the organization's list was read."""
    scope = github_access.Scope(app.TENANT, reach=lambda: (frozenset(reached), partial))
    scope.refresh_installed()
    return scope


def reader_of(github: app.GitHub, key: rsa.RSAPrivateKey, scope: github_access.Scope | None = None) -> SourceReader:
    held = app.provider(github, key)
    if scope is None:
        scope = scope_of(NAME)
        read_list(scope, NAME)
    return SourceReader(source=lambda: held, scope=lambda: scope)


def test_the_link_is_that_of_githubs_redirect_which_nobody_follows(key: rsa.RSAPrivateKey) -> None:
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    assert reader_of(github, key).link(COMMIT) == LINK
    minted = [call for call in github.calls if call.path.endswith("/access_tokens")]
    assert [call.body for call in minted] == [
        {"repositories": ["fixture-api"], "permissions": {"metadata": "read", "contents": "read"}}
    ]
    assert github.calls[-1].path == TARBALL


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((404, {"message": "Not Found"}, {}), "source_http_404"),
        ((200, b"code", {}), "source_http_200"),
        ((302, b"", {"location": "https://example.com/a.tar.gz"}), "source_refused"),
        ((302, b"", {"location": LINK + "x" * sources.MAX_LINK}), "source_refused"),
        ((302, b"", {}), "source_refused"),
    ],
)
def test_any_other_answer_is_no_link(
    key: rsa.RSAPrivateKey, answer: tuple[int, Any, dict[str, str]], code: str
) -> None:
    with pytest.raises(NotWritten) as raised:
        reader_of(app.GitHub(answers={("GET", TARBALL): answer}), key).link(COMMIT)
    assert raised.value.code == code


@pytest.mark.parametrize(
    "first",
    [
        (307, b"", {"location": LINK}),
        (302, b"", {}),
        (302, b"", {"location": "https://example.com/a.tar.gz"}),
        (403, {"message": "Forbidden"}, {}),
    ],
)
def test_a_link_that_comes_later_is_given_and_the_run_goes_on(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, first: tuple[int, Any, dict[str, str]]
) -> None:
    github = app.GitHub(answers={("GET", TARBALL): first})
    reader = reader_of(github, key)
    monkeypatch.setattr(sources, "SOURCE", [SimpleNamespace(link=lambda _commit: reader.link(COMMIT))])
    run = run_of(scene, vm(4, UNIT))
    device, job, claim = running(scene)
    ask(scene, device, job, claim)
    assert fetched(scene) == 0
    assert ask(scene, device, job, claim) == {"state": "waiting", "links": []}
    assert kept(scene, run) == ("measuring", None, None, None)
    github.answers["GET", TARBALL] = (302, b"", {"location": LINK})
    assert fetched(scene) == 1
    assert ask(scene, device, job, claim) == {"state": "ready", "links": [{"folder": None, "url": LINK}]}
    assert [call.path for call in github.requests()] == [TARBALL] * 2  # no redirect was followed
    assert end(scene, device, job, rows=[line(UNIT)])
    running(scene)  # the VM that enters the results
    assert kept(scene, run)[1:] == (None, None, None)


def asked_after(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, reader: SourceReader, commit: Commit = COMMIT
) -> tuple[UUID, VM]:
    """A run and its VM, which asks for its source a second after what the hub has read so far."""
    monkeypatch.setattr(sources, "SOURCE", [SimpleNamespace(link=lambda _commit: reader.link(commit))])
    run = run_of(scene, vm(4, UNIT))
    found = running(scene)
    later(scene, timedelta(seconds=1))
    ask(scene, *found)
    return run, found


@pytest.mark.parametrize("granted", [True, False])
def test_a_repository_is_refused_for_good_only_by_an_answer_from_after_the_vm_asked(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, granted: bool
) -> None:
    """GitHub's answer on the installation is kept for some minutes: the repository may be added to it since."""
    reached = [frozenset({"dfxswiss/other"})]

    def wall() -> float:
        return float(scene.now().timestamp())

    scope = github_access.Scope(app.TENANT, reach=lambda: (reached[0], False), clock=wall, wall=wall)
    scope.refresh_installed()
    read_list(scope, NAME)
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    run, device = asked_after(scene, monkeypatch, reader_of(github, key, scope))
    read_list(scope, NAME)  # the organization's list is read on every pass, GitHub's answer is the old one
    scope.refresh_installed()
    assert fetched(scene) == 0
    assert ask(scene, *device)["state"] == "waiting"
    assert kept(scene, run) == ("measuring", None, None, None)
    reached[0] = frozenset({NAME}) if granted else reached[0]
    later(scene, timedelta(seconds=github_access.INSTALLED_SECONDS))
    assert timedelta(seconds=github_access.INSTALLED_SECONDS) < sources.GIVE_UP
    scope.refresh_installed()
    read_list(scope, NAME)
    assert fetched(scene) == int(granted)
    assert ask(scene, *device)["state"] == ("ready" if granted else "gone")
    assert kept(scene, run)[3] == (None if granted else "not_permitted")


@pytest.mark.parametrize("granted", [True, False])
def test_a_repository_on_a_further_account_is_refused_only_by_a_check_from_after_the_vm_asked(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, granted: bool
) -> None:
    """GitHub's answer was asked for after the VM asked, but its part of a further account is that of the last check."""

    def wall() -> float:
        return float(scene.now().timestamp())

    checked: list[tuple[frozenset[str], float]] = [(frozenset({"dfxswiss/other"}), wall())]
    scope = github_access.Scope(
        app.TENANT, reach=lambda: (checked[0][0], False, {}, checked[0][1]), clock=wall, wall=wall
    )

    def read_all() -> None:
        later(scene, timedelta(seconds=1))
        read_list(scope, NAME)
        scope.refresh_installed(anew=True)

    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    read_all()
    run, device = asked_after(scene, monkeypatch, reader_of(github, key, scope))
    read_all()
    assert fetched(scene) == 0
    assert ask(scene, *device)["state"] == "waiting"
    assert kept(scene, run) == ("measuring", None, None, None)
    checked[0] = (frozenset({NAME}) if granted else checked[0][0], wall())
    read_all()
    assert fetched(scene) == int(granted)
    assert ask(scene, *device)["state"] == ("ready" if granted else "gone")
    assert kept(scene, run)[3] == (None if granted else "not_permitted")


@pytest.mark.parametrize("granted", [True, False])
def test_the_scope_of_the_merge_executor_says_when_a_further_account_was_checked(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, granted: bool
) -> None:
    """The reader as the hub has it: its scope is the one the merge executor fills from the hub's tokens."""

    def wall() -> float:
        return float(scene.now().timestamp())

    link = f"https://codeload.github.com/{further.GIFT}/legacy.tar.gz/{HEAD}?token=signed"
    world = further.World()
    world.gifts.clock = world.own.clock
    world.gifts.selected = frozenset({"shop-api"})
    world.gifts.answers["GET", f"/repos/{further.GIFT}/tarball/{HEAD}"] = (302, b"", {"location": link})
    world.own.clock[0] = wall()
    made = further._verified(world, key)
    scope = github_access.Scope(app.TENANT, reach=HubTokens(lambda: made).reach, clock=wall, wall=wall)
    monkeypatch.setattr(merging_jobs._Wired, "scope", scope)

    def executor_pass() -> None:
        later(scene, timedelta(seconds=1))
        world.own.clock[0] = wall()
        scope.refresh_installed(anew=True)
        read_list(scope, further.GIFT)

    executor_pass()
    commit = Commit(app.TENANT, further.GIFT, None, HEAD)
    run, device = asked_after(scene, monkeypatch, SourceReader(source=lambda: made), commit)
    if granted:
        world.gifts.selected = frozenset({"shop", "shop-api"})
    executor_pass()  # after the VM asked, with the further account as it was checked before
    assert fetched(scene) == 0
    assert ask(scene, *device)["state"] == "waiting"
    assert kept(scene, run) == ("measuring", None, None, None)
    made.verify_further()  # the job `dfx_app.verify`
    executor_pass()
    assert fetched(scene) == int(granted)
    assert ask(scene, *device)["state"] == ("ready" if granted else "gone")
    assert kept(scene, run)[3] == (None if granted else "not_permitted")


@pytest.mark.parametrize("granted", [True, False])
def test_a_permission_is_missing_for_good_only_by_a_verification_from_after_the_vm_asked(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, granted: bool
) -> None:
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    github.clock[0] = scene.now().timestamp()
    del github.installation["permissions"]["contents"]
    held = app.provider(github, key)
    held.verify()
    scope = scope_of(NAME)
    read_list(scope, NAME)
    run, device = asked_after(scene, monkeypatch, SourceReader(source=lambda: held, scope=lambda: scope))
    assert fetched(scene) == 0
    assert kept(scene, run) == ("measuring", None, None, None)
    if granted:
        github.installation["permissions"]["contents"] = "read"
    github.clock[0] = scene.now().timestamp() + 1
    held.verify()  # the job `dfx_app.verify`
    assert fetched(scene) == int(granted)
    assert ask(scene, *device)["state"] == ("ready" if granted else "gone")
    assert kept(scene, run)[3] == (None if granted else "permission_missing")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"account": {"login": "DFXswiss", "type": "Organization"}}, None),
        ({"permissions": None}, None),
        ({"account": {"id": 0, "login": "DFXswiss", "type": "Organization"}}, None),
        ({"app_id": 0}, None),
        ({"target_type": ""}, None),
        ({"suspended_at": 0}, None),
        ({"permissions": {**app.FULL, "contents": 0}}, None),
        ({"app_id": 1}, "installation_mismatch"),
        ({"account": {"id": 9999, "login": "DFXswiss", "type": "Organization"}}, "installation_mismatch"),
        ({"suspended_at": "2026-12-26T00:00:00Z"}, "installation_suspended"),
    ],
)
def test_an_answer_about_the_installation_that_lacks_a_fact_or_its_form_ends_no_run(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, change: dict[str, Any], code: str | None
) -> None:
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    whole = dict(github.installation)
    github.installation.update(change)
    run, device = asked_after(scene, monkeypatch, reader_of(github, key))
    assert fetched(scene) == 0
    assert kept(scene, run)[3] == code
    github.installation.update(whole)
    assert fetched(scene) == int(code is None)
    assert ask(scene, *device)["state"] == ("ready" if code is None else "gone")


def test_the_provider_is_looked_up_once_for_a_link(key: rsa.RSAPrivateKey) -> None:
    """A job of the hub puts it in place, so it may come right after the look."""
    held = app.provider(app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})}), key)
    unlisted = scope_of(NAME)
    read_list(unlisted, "dfxswiss/other")
    looks = [held, held, None]
    with pytest.raises(NotWritten, match="not_configured"):
        SourceReader(source=looks.pop, scope=lambda: unlisted).link(COMMIT)
    assert looks == [held, held]
    with pytest.raises(NotWritten, match="not_permitted"):
        SourceReader(source=looks.pop, scope=lambda: unlisted).link(COMMIT)
    assert looks == [held]
    looks = [held, None]
    public = SourceReader(source=looks.pop, scope=lambda: unlisted).link(Commit(app.TENANT, CORE, None, HEAD))
    assert public == sources.PUBLIC.format(repo=CORE, head=HEAD)
    assert looks == [held]


def test_a_repository_is_refused_only_by_lists_that_were_read(key: rsa.RSAPrivateKey) -> None:
    """After a start of the hub GitHub's answer is there before the organization's list."""
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    unread = github_access.Scope(app.TENANT, reach=lambda: None)
    for scope in (unread, scope_of(NAME)):
        with pytest.raises(NotWritten, match="scope_unknown"):
            reader_of(github, key, scope).link(COMMIT)
    read_list(scope, "dfxswiss/other")
    with pytest.raises(NotWritten, match="not_permitted"):
        reader_of(github, key, scope).link(COMMIT)
    read_list(scope, NAME)
    assert reader_of(github, key, scope).link(COMMIT) == LINK


@pytest.mark.parametrize(("partial", "code"), [(True, "scope_unknown"), (False, "not_permitted")])
def test_a_listed_repository_is_refused_only_by_a_complete_answer(
    key: rsa.RSAPrivateKey, partial: bool, code: str
) -> None:
    scope = scope_of("other-org/service", partial=partial)
    read_list(scope, NAME)
    with pytest.raises(NotWritten, match=code):
        reader_of(app.GitHub(), key, scope).link(COMMIT)


def test_one_look_at_the_scope_decides(key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's next answer, which lacks the repository for a while, comes right after it."""
    scope = scope_of(NAME)
    read_list(scope, NAME)
    looks = [scope.seen()]
    monkeypatch.setattr(scope, "seen", looks.pop)
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    assert reader_of(github, key, scope).link(COMMIT) == LINK
    assert looks == []


def test_a_repository_without_a_name_has_no_link() -> None:
    with pytest.raises(NotWritten, match="repository_unknown"):
        SourceReader(source=lambda: None, scope=lambda: None).link(Commit("org", None, "api", HEAD))


def test_a_hub_without_the_app_names_only_a_public_repository() -> None:
    held = SourceReader(source=lambda: None, scope=lambda: None)
    assert held.link(Commit("org", CORE, None, HEAD)) == f"https://codeload.github.com/{CORE}/tar.gz/{HEAD}"
    with pytest.raises(NotWritten, match="not_configured"):
        held.link(COMMIT)


def test_a_redirect_is_in_no_repr(key: rsa.RSAPrivateKey) -> None:
    github = app.GitHub(answers={("GET", TARBALL): (302, b"", {"location": LINK})})
    client = app.provider(github, key).role("reader").client("measuring.source", COMMIT.name or "", tenant=app.TENANT)
    answer = client.request("GET", TARBALL)
    assert (answer.status, answer.location) == (302, LINK)
    assert "signed" not in repr(answer)


def test_the_times_fit_githubs_link_and_the_life_of_a_vm() -> None:
    assert timedelta(minutes=5) > sources.FRESH
    assert sources.GIVE_UP < rules.SILENT
    assert httpx.URL(sources.HOST).host == "codeload.github.com"
