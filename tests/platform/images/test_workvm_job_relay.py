"""ADR-2970: the model access of a run in the job helper (`workvm-job`, helper version 10).

`relaykey` makes a key of the VM and prints its public half; `start` opens the grant the central executor sealed to that
key (`agent_runner.relay.runs.issue`, the real one), removes the key and gives the job the relay's address and the token,
which is on no disk and masked in the output. The helper is imported from its path; the job is a real `bash` process."""

from __future__ import annotations

import io
import json
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.relay import book as books
from agent_runner.relay import runs
from agent_runner.workvm import jobs

from .test_workvm_job_vault import job, systemd

__all__ = ["job"]

PLACEMENT = "01a269d0-0000-7000-8000-000000000011"
OTHER = "01a269d0-0000-7000-8000-000000000012"
EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
RELAY = "https://relay.example/relay/v1"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def tmpfs(job: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job, "RELAY_KEY", str(tmp_path / "run" / "workvm-relay" / "key"))


def public(job: Any, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    job.main(["relaykey"])
    found = jobs.relay_key(jobs.ShellResult(0, capsys.readouterr().out.encode(), False))
    assert found is not None
    return found


def grant(key: str, placement: str = PLACEMENT) -> dict[str, str]:
    session = books.Listed("s", "", "o", "w", key, "claude", None, None)
    listed = runs.Listed(placement, key, ("m",), 10, session)
    issued = runs.issue(listed, executor=EXECUTOR, relay=RELAY, now=NOW)
    return {"sealed": issued.sealed, "placement_id": placement, "grant_id": issued.grant_id}


def sealed_text(key: str, document: Any) -> dict[str, str]:
    sealed = hpke.seal(b64u_decode(key), runs.info(PLACEMENT), json.dumps(document).encode())
    return {"sealed": b64u_encode(sealed), "placement_id": PLACEMENT, "grant_id": OTHER}


def start(job: Any, monkeypatch: pytest.MonkeyPatch, name: str, command: str, relay: Any, **more: Any) -> Path:
    systemd(monkeypatch, job)
    spec = json.loads(jobs.start_input(command, [], None, relay=None)) | {"relay": relay} | more
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps(spec)))
    job.cmd_start(name, "/", "0")
    return Path(job.ROOT) / name


def test_the_key_is_fresh_each_time_and_its_private_half_stays_in_the_vm(
    job: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    first, path = public(job, capsys), Path(job.RELAY_KEY)
    private = path.read_bytes()
    assert len(private) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert public(job, capsys) != first
    assert path.read_bytes() != private


def test_a_job_gets_the_relay_and_its_token_which_is_on_no_disk_and_in_no_output(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    relay = grant(public(job, capsys))
    name = "j-00000000f001"
    command = (
        'echo "url=$ANTHROPIC_BASE_URL token=$ANTHROPIC_AUTH_TOKEN"; printf %s "$ANTHROPIC_AUTH_TOKEN" | base64 -w0;'
        ' echo " length=${#ANTHROPIC_AUTH_TOKEN}"'
    )
    real_run = job.subprocess.run
    directory = start(job, monkeypatch, name, command, relay)
    assert not Path(job.RELAY_KEY).exists()  # the key goes with the grant it opened
    secrets = json.loads((Path(job.VAULT_ROOT) / name / "secrets.json").read_text())
    token = secrets["env"]["ANTHROPIC_AUTH_TOKEN"]
    assert secrets["mask"] == [token]
    spec = json.loads((directory / "spec.json").read_text())
    assert spec["env"] == {"ANTHROPIC_BASE_URL": f"{RELAY}/anthropic-messages"}
    monkeypatch.setattr(job.subprocess, "run", real_run)
    job.cmd_run(name)
    output = (directory / "output").read_text()
    assert output == f"url={RELAY}/anthropic-messages token=[hidden]\n[hidden] length=43\n"
    assert all(token.encode() not in path.read_bytes() for path in directory.iterdir())
    assert token not in capsys.readouterr().out


def test_a_grant_of_another_key_or_run_or_a_broken_one_starts_nothing(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    foreign = grant(public(job, capsys))
    good = json.loads(
        '{"executor":"e","grant_id":"g","issued_at":"t","placement_id":"p","relay":"https://r/x","token":"t","v":1,'
        '"wire":"anthropic-messages"}'
    ) | {"grant_id": OTHER, "placement_id": PLACEMENT, "token": "A" * 43}

    def cases(key: str) -> list[Any]:
        own = grant(key)
        return [
            foreign,  # sealed to the key before
            {**own, "placement_id": OTHER},  # another run's: the `info` differs
            {**own, "placement_id": "é"},
            {**own, "grant_id": OTHER},
            {**own, "sealed": "no base64!"},
            {**own, "sealed": "AAAA"},
            {**own, "sealed": 7},
            {"sealed": own["sealed"]},
            [],
            sealed_text(key, []),
            sealed_text(key, {**good, "more": 1}),
            sealed_text(key, {**good, "v": 2}),
            sealed_text(key, {**good, "relay": "http://relay.example/x"}),
            sealed_text(key, {**good, "relay": 7}),
            sealed_text(key, {**good, "wire": "other"}),
            sealed_text(key, {**good, "token": "short"}),
            sealed_text(key, {**good, "token": None}),
        ]

    for index in range(len(cases(public(job, capsys)))):
        relay = cases(public(job, capsys))[index]
        with pytest.raises(SystemExit) as ended:
            start(job, monkeypatch, "j-00000000f002", "true", relay)
        assert ended.value.code == 2, index
        said = capsys.readouterr().err
        assert "model access" in said, index
        assert "A" * 43 not in said
        assert not (Path(job.ROOT) / "j-00000000f002").exists()
    # the same document in its right form does start
    start(job, monkeypatch, "j-00000000f003", "true", sealed_text(public(job, capsys), good))


def test_without_a_key_or_with_a_second_token_nothing_starts(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    relay = grant(public(job, capsys))
    vault = [{"name": "ANTHROPIC_AUTH_TOKEN", "value": "x", "as": "env"}]
    with pytest.raises(SystemExit):
        start(job, monkeypatch, "j-00000000f004", "true", relay, vault=vault)
    assert "invalid vault items" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # the key was used up by the try before
        start(job, monkeypatch, "j-00000000f005", "true", relay)
    assert "could not be opened" in capsys.readouterr().err


def test_the_runner_reads_only_a_key_and_knows_the_helper() -> None:
    assert jobs.relay_key_argv()[-1] == "relaykey"
    for answer in (
        jobs.ShellResult(1, b"A" * 43, False),
        jobs.ShellResult(0, b"A" * 43, True),
        jobs.ShellResult(0, b"A" * 42, False),
        jobs.ShellResult(0, b"\xff" * 43, False),
    ):
        assert jobs.relay_key(answer) is None
    assert jobs.HELPER_VERSION >= jobs.RELAY_HELPER == 10
    assert json.loads(jobs.start_input("true", [], None, relay={"sealed": "x"}))["relay"] == {"sealed": "x"}
