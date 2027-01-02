"""The source of the VMs of the measuring runs (`agent_hub.measuring.sources`, ADR-2852 point 19): the device asks for
it once its VM is there, the job fetches the links, and only that device gets them, while they are fresh. The scene is
that of the placed VMs (`test_place.py`)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring import read, rules, sources
from agent_hub.measuring.sources import Commit, SourceReader
from agent_hub.measuring.writer import NotWritten
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.dfx_app import support as app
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


class Scope:
    known = True

    def permits(self, _org: str, _repo: str) -> bool:
        return True


class Open(Scope):
    """GitHub's answer about the accounts came, but the one of this repository is not read yet."""

    def permits(self, _org: str, _repo: str) -> bool:
        return False

    def decides(self, _repo: str) -> bool:
        return False


COMMIT = Commit(app.TENANT, "DFXswiss/fixture-api", "api", HEAD)
TARBALL = f"/repos/DFXswiss/fixture-api/tarball/{HEAD}"
LINK = f"https://codeload.github.com/DFXswiss/fixture-api/legacy.tar.gz/{HEAD}?token=signed"


def reader_of(github: app.GitHub, key: rsa.RSAPrivateKey) -> SourceReader:
    held = app.provider(github, key)
    return SourceReader(source=lambda: held, scope=Scope)  # type: ignore[arg-type]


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


def test_a_repository_whose_account_is_not_read_yet_is_not_refused(key: rsa.RSAPrivateKey) -> None:
    """So no run ends for it (`sources.LASTING`)."""
    held = app.provider(app.GitHub(answers={}), key)
    with pytest.raises(NotWritten, match="scope_unknown"):
        SourceReader(source=lambda: held, scope=Open).link(COMMIT)  # type: ignore[arg-type]
    assert "scope_unknown" not in sources.LASTING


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
