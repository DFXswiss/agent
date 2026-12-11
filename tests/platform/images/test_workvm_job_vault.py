"""ADR-904 decision 3 (stage S1c): vault items of a work VM job in the job helper (`workvm-job`, helper version 6).

`start` places the items below `VAULT_ROOT` (a tmpfs in the VM) - never a value in the job's directory -, the supervisor
reads and removes the secrets before the command starts, puts them into the environment or a file (0600) and removes
the files when the command ends, and masks every value in the output before it is written, as it is, Base64,
URL-encoded and JSON-escaped, also split across reads. The helper is imported from its path (no systemd, no VM); the
commands of the supervisor tests are real `bash` processes."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from agent_runner.workvm import jobs

HELPER = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"
TOKEN = "tok-5ecret/value+with=signs"
NOTE = 'key "file"\nline two\n'


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_vault", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_vault", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", str(tmp_path / "jobs"))
    monkeypatch.setattr(module, "VAULT_ROOT", str(tmp_path / "run" / "workvm-vault"))
    monkeypatch.setattr(module.signal, "signal", lambda _signum, _handler: None)
    monkeypatch.setattr(module, "lower_own_oom", lambda: None)
    monkeypatch.setattr(module.os, "killpg", lambda _pgid, _signum: None)
    monkeypatch.setitem(module.BASE_ENV, "HOME", str(tmp_path))
    return module


def systemd(monkeypatch: pytest.MonkeyPatch, job: Any) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(job.subprocess, "run", run)
    return calls


def start(job: Any, monkeypatch: pytest.MonkeyPatch, name: str, command: str, vault: list[dict[str, str]]) -> Path:
    systemd(monkeypatch, job)
    spec = {"command": command, "env": {"PLAIN": "1"}, "vault": vault}
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps(spec)))
    job.cmd_start(name, "/", "0")
    return Path(job.ROOT) / name


# -- the masking -----------------------------------------------------------------------------------------------------


def variants(value: str) -> list[bytes]:
    raw = value.encode()
    return [raw, base64.b64encode(raw), urllib.parse.quote(value, safe="").encode(), json.dumps(value)[1:-1].encode()]


def masked(job: Any, values: list[Any], pieces: list[bytes]) -> bytes:
    masker = job.Masker(values)
    joined: bytes = b"".join(masker.feed(piece) for piece in pieces) + masker.end()
    return joined


def test_every_form_of_a_value_is_masked(job: Any) -> None:
    for form in variants(TOKEN) + variants(NOTE):
        assert masked(job, [TOKEN, NOTE], [b"before " + form + b" after\n"]) == b"before [hidden] after\n"


def test_a_value_split_across_reads_is_masked(job: Any) -> None:
    text = b"x=" + TOKEN.encode() + b";y=" + base64.b64encode(TOKEN.encode()) + b"\n"
    for cut in range(len(text) + 1):
        assert masked(job, [TOKEN], [text[:cut], text[cut:]]) == b"x=[hidden];y=[hidden]\n", cut
    # one byte at a time
    assert masked(job, [TOKEN], [bytes([byte]) for byte in text]) == b"x=[hidden];y=[hidden]\n"


def test_only_what_may_begin_a_value_is_held_back(job: Any) -> None:
    masker = job.Masker([TOKEN])
    assert masker.feed(b"plain text tok") == b"plain text "  # "tok" may begin the value
    assert masker.held == b"tok"
    assert masker.feed(b"en\n") == b"token\n"  # it did not
    assert masker.feed(b"no prefix here\n") == b"no prefix here\n"


def test_a_held_part_at_the_end_is_masked_only_when_it_is_long_enough(job: Any) -> None:
    assert masked(job, [TOKEN], [b"cut tok-5ec"]) == b"cut [hidden]"  # at least MASK_MIN_PARTIAL bytes
    assert masked(job, [TOKEN], [b"cut tok"]) == b"cut tok"  # shorter: written as it is


def test_a_masker_without_values_passes_everything(job: Any) -> None:
    assert masked(job, ["", None, 7], [b"a", b"b"]) == b"ab"


# -- start: the items in the tmpfs -----------------------------------------------------------------------------------


def test_start_places_the_items_in_the_tmpfs_and_never_a_value_in_the_job(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = [{"name": "TOKEN", "value": TOKEN, "as": "env"}, {"name": "KEY_FILE", "value": NOTE, "as": "file"}]
    directory = start(job, monkeypatch, "j-00000000e001", "true", vault)
    capsys.readouterr()
    written = json.loads((directory / "spec.json").read_text())
    assert written["vault"] == [{"name": "TOKEN", "as": "env"}, {"name": "KEY_FILE", "as": "file"}]
    assert written["env"] == {"PLAIN": "1"}
    for path in directory.iterdir():
        assert TOKEN.encode() not in path.read_bytes()
    place = Path(job.VAULT_ROOT) / "j-00000000e001"
    assert stat.S_IMODE(place.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(job.VAULT_ROOT).stat().st_mode) == 0o700
    secrets = json.loads((place / "secrets.json").read_text())
    assert secrets == {"env": {"TOKEN": TOKEN, "KEY_FILE": str(place / "KEY_FILE")}, "mask": [TOKEN, NOTE]}
    for name in ("secrets.json", "KEY_FILE"):
        assert stat.S_IMODE((place / name).stat().st_mode) == 0o600
    assert (place / "KEY_FILE").read_text() == NOTE


@pytest.mark.parametrize(
    "vault",
    [
        {"name": "A", "value": "x", "as": "env"},
        [{"name": "1A", "value": "x", "as": "env"}],
        [{"name": "A", "value": 7, "as": "env"}],
        [{"name": "A", "value": "x", "as": "argv"}],
        [{"name": "A", "value": "x"}],
        [{"name": "A", "value": "x\x00y", "as": "env"}],
        [{"name": "A", "value": "x\ud800y", "as": "file"}],
        [{"name": "A", "value": "x", "as": "env"}, {"name": "A", "value": "y", "as": "file"}],
        ["A"],
    ],
)
def test_start_refuses_invalid_items_before_anything_is_written(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], vault: Any
) -> None:
    with pytest.raises(SystemExit):
        start(job, monkeypatch, "j-00000000e002", "true", vault)
    assert "invalid vault items" in capsys.readouterr().err
    assert not (Path(job.ROOT) / "j-00000000e002").exists()
    assert not (Path(job.VAULT_ROOT) / "j-00000000e002").exists()


def test_a_nul_is_allowed_in_a_file(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start(job, monkeypatch, "j-00000000e003", "true", [{"name": "BLOB", "value": "a\x00b", "as": "file"}])
    capsys.readouterr()
    assert (Path(job.VAULT_ROOT) / "j-00000000e003" / "BLOB").read_bytes() == b"a\x00b"


def test_start_sweeps_the_items_of_jobs_that_ended_or_are_gone(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = Path(job.VAULT_ROOT)
    for name, state in (("j-00000000e010", "exited"), ("j-00000000e011", "running"), ("j-00000000e012", None)):
        (root / name).mkdir(parents=True)
        if state is not None:
            (Path(job.ROOT) / name).mkdir(parents=True)
            (Path(job.ROOT) / name / "state.json").write_text(json.dumps({"state": state}))
    (root / "other").mkdir()
    start(job, monkeypatch, "j-00000000e013", "true", [])
    capsys.readouterr()
    assert sorted(path.name for path in root.iterdir()) == ["j-00000000e011", "other"]
    assert "vault" not in json.loads((Path(job.ROOT) / "j-00000000e013" / "spec.json").read_text())


@pytest.mark.parametrize("failure", [subprocess.CalledProcessError(1, ["systemd-run"]), OSError("no systemd-run")])
def test_a_unit_that_cannot_start_leaves_no_item_and_records_the_end(
    job: Any, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def refused(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise failure

    monkeypatch.setattr(job.subprocess, "run", refused)
    vault = [{"name": "T", "value": TOKEN, "as": "env"}, {"name": "F", "value": NOTE, "as": "file"}]
    spec = {"command": "true", "vault": vault}
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps(spec)))
    with pytest.raises(type(failure)):
        job.cmd_start("j-00000000e030", "/", "0")
    assert not (Path(job.VAULT_ROOT) / "j-00000000e030").exists()
    directory = Path(job.ROOT) / "j-00000000e030"
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["reason"]) == ("killed", "not_started")
    assert TOKEN.encode() not in b"".join(path.read_bytes() for path in directory.iterdir())


def test_items_that_cannot_be_written_leave_nothing_and_record_the_end(
    job: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A value no file can hold (`UnicodeEncodeError` while the items are written): the part written goes, the job
    ends `not_started`, and the error reaches the runner."""
    systemd(monkeypatch, job)
    placing = job.place_vault

    def place(job_id: str, items: list[dict[str, str]]) -> None:
        placing(job_id, items[:1])
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(job, "place_vault", place)
    vault = [{"name": "T", "value": TOKEN, "as": "file"}, {"name": "U", "value": "u", "as": "file"}]
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": "true", "vault": vault})))
    with pytest.raises(UnicodeEncodeError):
        job.cmd_start("j-00000000e031", "/", "0")
    assert not (Path(job.VAULT_ROOT) / "j-00000000e031").exists()
    final = json.loads((Path(job.ROOT) / "j-00000000e031" / "state.json").read_text())
    assert (final["state"], final["reason"]) == ("killed", "not_started")


def test_start_sweeps_the_items_of_a_job_whose_supervisor_never_ran(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No state file: the items go once the job is older than the start grace and its unit is not active."""
    root, now = Path(job.VAULT_ROOT), job.now_ms()
    active = {"j-00000000e042"}
    monkeypatch.setattr(job, "unit_active", lambda name: name in active)
    cases = {
        "j-00000000e040": now - job.START_GRACE_MS - 1,  # old, inactive: swept
        "j-00000000e041": now,  # within the grace: kept
        "j-00000000e042": now - job.START_GRACE_MS - 1,  # old, its unit runs: kept
        "j-00000000e043": None,  # no time in its spec (a start writes it before the items): within the grace, kept
    }
    for name, created in cases.items():
        (root / name).mkdir(parents=True)
        (Path(job.ROOT) / name).mkdir(parents=True)
        spec = {} if created is None else {"created_at": created}
        (Path(job.ROOT) / name / "spec.json").write_text(json.dumps(spec))
    start(job, monkeypatch, "j-00000000e044", "true", [])
    capsys.readouterr()
    assert sorted(path.name for path in root.iterdir()) == ["j-00000000e041", "j-00000000e042", "j-00000000e043"]


def test_a_concurrent_start_never_sweeps_a_job_about_to_start(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`start` writes the spec (names and forms, no value) before the items, so a sweep of another `start` that runs
    between the two sees a young job and keeps its items."""
    monkeypatch.setattr(job, "unit_active", lambda _name: False)
    placing = job.place_vault
    seen: list[dict[str, Any]] = []

    def place(job_id: str, items: list[dict[str, str]]) -> None:
        seen.append(json.loads((Path(job.ROOT) / job_id / "spec.json").read_text()))
        placing(job_id, items)
        job.sweep_vault()  # another start sweeps right now

    monkeypatch.setattr(job, "place_vault", place)
    start(job, monkeypatch, "j-00000000e045", "true", [{"name": "T", "value": TOKEN, "as": "file"}])
    capsys.readouterr()
    assert seen[0]["vault"] == [{"name": "T", "as": "file"}]
    assert TOKEN not in json.dumps(seen)
    assert (Path(job.VAULT_ROOT) / "j-00000000e045" / "T").read_text() == TOKEN


def test_a_supervisor_whose_items_are_gone_never_runs_the_command(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[Any] = []
    directory = start(job, monkeypatch, "j-00000000e046", "echo ran", [{"name": "T", "value": TOKEN, "as": "env"}])
    capsys.readouterr()
    job.clear_vault("j-00000000e046")  # swept or removed before the supervisor ran
    monkeypatch.setattr(job.subprocess, "Popen", lambda *args, **kwargs: started.append(args))
    job.cmd_run("j-00000000e046")
    assert started == []
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["exit_code"], final["reason"]) == ("killed", None, "vault_missing")
    assert (directory / "output").read_bytes() == f"[workvm-job] {job.REASONS['vault_missing']}\n".encode()


def test_without_the_tmpfs_directory_nothing_is_swept(job: Any) -> None:
    job.sweep_vault()
    assert not Path(job.VAULT_ROOT).exists()


# -- the supervisor --------------------------------------------------------------------------------------------------


def run_job(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, command: str
) -> Path:
    vault = [{"name": "TOKEN", "value": TOKEN, "as": "env"}, {"name": "KEY_FILE", "value": NOTE, "as": "file"}]
    directory = start(job, monkeypatch, name, command, vault)
    capsys.readouterr()
    job.cmd_run(name)
    return directory


def test_the_command_gets_the_items_and_its_output_is_masked(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command = (
        'ls "$(dirname "$KEY_FILE")"; echo "env=$TOKEN plain=$PLAIN"; printf %s "$TOKEN" | base64; cat "$KEY_FILE";'
        ' echo "$TOKEN" >&2; test -r "$KEY_FILE" && echo readable'
    )
    directory = run_job(job, monkeypatch, capsys, "j-00000000e020", command)
    output = (directory / "output").read_bytes()
    assert output == b"KEY_FILE\nenv=[hidden] plain=1\n[hidden]\n[hidden][hidden]\nreadable\n"
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["exit_code"]) == ("exited", 0)
    assert not (Path(job.VAULT_ROOT) / "j-00000000e020").exists()  # the file went with the command


def test_a_background_process_keeps_writing_masked_output(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(job, "PUMP_GRACE", 0.0)
    command = '(sleep 0.3; echo "late $TOKEN") & echo started'
    directory = run_job(job, monkeypatch, capsys, "j-00000000e021", command)
    assert (directory / "output").read_bytes() == b"started\nlate [hidden]\n"
    assert json.loads((directory / "state.json").read_text())["state"] == "exited"


def test_a_command_that_cannot_start_leaves_no_item(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(argv: list[str], **kwargs: Any) -> None:
        raise FileNotFoundError("/workspace/missing")

    directory = start(job, monkeypatch, "j-00000000e022", "true", [{"name": "T", "value": TOKEN, "as": "file"}])
    capsys.readouterr()
    monkeypatch.setattr(job.subprocess, "Popen", refused)
    job.cmd_run("j-00000000e022")
    assert json.loads((directory / "state.json").read_text())["exit_code"] == 127
    assert not (Path(job.VAULT_ROOT) / "j-00000000e022").exists()


def test_the_secrets_are_read_once(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start(job, monkeypatch, "j-00000000e023", "true", [{"name": "T", "value": TOKEN, "as": "env"}])
    capsys.readouterr()
    assert job.take_secrets("j-00000000e023") == {"env": {"T": TOKEN}, "mask": [TOKEN]}
    assert job.take_secrets("j-00000000e023") == {}
    (Path(job.VAULT_ROOT) / "j-00000000e023" / "secrets.json").write_text("[1]")
    assert job.take_secrets("j-00000000e023") == {}
    with pytest.raises(SystemExit):
        job.vault_dir("../x")


def test_a_pipe_that_fails_to_read_ends_the_pump(job: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reader, writer = os.pipe()
    os.write(writer, b"x " + TOKEN.encode())
    os.close(writer)
    reads = iter([b"x " + TOKEN.encode()])

    def read(_fd: int, _size: int) -> bytes:
        try:
            return next(reads)
        except StopIteration:
            raise OSError("gone") from None

    monkeypatch.setattr(job.os, "read", read)
    target = tmp_path / "out"
    job.pump(reader, str(target), job.Masker([TOKEN]))
    assert target.read_bytes() == b"x [hidden]"


def test_the_helper_places_items_from_version_6_on(job: Any) -> None:
    assert job.HELPER_VERSION >= jobs.VAULT_HELPER == 6
