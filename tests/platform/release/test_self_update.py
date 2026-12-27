"""`scripts/release/self_update.py`: the root-owned update service of a platform runner device (ADR-1821 section 14).

Real tools stand in for the device: `git` with a small repository whose last commit is the approved merge, `ssh-keygen`,
and a software passkey that signs as the approving person's authenticator does. The release's `runner_update.py` is a
stub that writes down how it was called; every refusal is proven by that it was never called.

| Case | Expected |
|---|---|
| an approved release | `runner_update.py` of exactly that commit runs as `all --commit <commit> --exact`, with the
  service's own clock as `--began`; `done` |
| no signature, a broken one, one over another text, a deploy approval, another origin, no verified person | refused |
| a key the operators did not name, also beside the allowed one's broken signature | refused |
| an expired approval, one from the future | refused |
| another commit, another tree, a commit with other parents, one GitHub does not have | refused |
| an older release, by `current`, by the last one this service installed and by an operator's newer one | refused |
| an order for another device, a free argument, a changed request, a broken file | refused |
| the same release again, one interrupted before | never run again |
| an order the hub no longer names, before or during the checks | nothing runs, nothing is stored |
| an approval that expires during the checks, or while the start is written down | refused, nothing ran |
| a command or an update that hangs | ended with every process it started; the next order counts |
| a fetch, a command, the clock or a file fails before the update | looked at again for `RETRY`, then refused |
| the keys or the floor change during the checks | nothing runs; the next run checks with the new ones |
| another release run works on the device | the update waits for it, every check runs again before each try, and all
  tries share one limit |
| the update's process cannot start, or the runner took the order away at the start | the start is taken back |
| the release's update fails | its reason and exit code; nothing is tried again |
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_hub.deploy import sshsig
from agent_hub.release import text, update
from tests.platform.hub.deploy.test_passkey import Authenticator, wrap

ROOT = Path(__file__).resolve().parents[3]
DEVICE = "0193002d-0000-7000-8000-0000000000d1"
OTHER_DEVICE = "0193002d-0000-7000-8000-0000000000d2"
ISSUED = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
NOW = ISSUED + timedelta(hours=1)
STUB = """import json, os, sys
with open({log!r}, "a") as log:
    log.write(json.dumps([sys.argv[1:], sorted(os.environ), sys.flags.isolated]) + "\\n")
print("release.host update=current")
print({line!r})
sys.exit({code})
"""


def _load(name: str, known_as: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(known_as, ROOT / "scripts" / "release" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[known_as] = module
    spec.loader.exec_module(module)
    return module


su = _load("self_update", "self_update")
GIT, SSH_KEYGEN = shutil.which("git"), shutil.which("ssh-keygen")


def _git(repo: Path, *args: str) -> str:
    assert GIT is not None
    env = {"PATH": os.environ["PATH"], "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": "t", f"GIT_{role}_EMAIL": "t@example.com", f"GIT_{role}_DATE": "1700000000 +0000"}
    done = subprocess.run([GIT, "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Bench:
    """A device with the service installed, GitHub as a local repository and one approved release."""

    def __init__(self, tmp_path: Path) -> None:
        assert GIT is not None
        assert SSH_KEYGEN is not None
        self.github, self.log = tmp_path / "github", tmp_path / "calls"
        self.github.mkdir()
        _git(self.github, "init", "--quiet", "-b", "main")
        for key in ("allowFilter", "allowAnySHA1InWant"):  # as GitHub answers
            _git(self.github, "config", f"uploadpack.{key}", "true")
        self.before = self.commit("before")
        self.installed = self.commit("installed", self.before)
        self.base = self.commit("base", self.installed)
        self.head = self.commit("head", self.installed)
        self.merge = self.commit("release", self.base, self.head)
        self.key = Authenticator()
        self.runner = tmp_path / "runner"
        (self.runner / "releases" / self.installed).mkdir(parents=True)
        (self.runner / "release").mkdir()
        self.current, self.order = self.runner / "current", self.runner / "release" / "order.json"
        self.switch(self.installed)
        base = tmp_path / "service"
        base.mkdir()
        self.now, self.corrected = NOW, 0.0
        self.place = su.Place(
            base=base,
            repo_url=self.github.as_uri(),
            git=GIT,
            ssh_keygen=SSH_KEYGEN,
            lock=tmp_path / "release.lock",
            owner=os.getuid(),
            now=lambda: self.now,
            clock=lambda: self.now.timestamp() - self.corrected,
            sleep=lambda _seconds: None,
            env={"PATH": os.environ["PATH"], "SUDO_USER": "operator", "SECRET": "x"},
        )
        self.configure(self.key)

    def commit(self, name: str, *parents: str, code: int = 0, line: str = "release.all result=green") -> str:
        """A commit whose `runner_update.py` is the stub that ends with `code` after `line`."""
        script = self.github / su.UPDATE_SCRIPT
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(STUB.format(log=str(self.log), line=line, code=code), encoding="utf-8")
        (self.github / "name").write_text(name, encoding="utf-8")
        _git(self.github, "add", "-A")
        named = [part for parent in parents for part in ("-p", parent)]
        made = _git(self.github, "commit-tree", _git(self.github, "write-tree"), *named, "-m", name)
        _git(self.github, "update-ref", f"refs/heads/{name}", made)
        return made

    def switch(self, commit: str) -> None:
        self.current.unlink(missing_ok=True)
        self.current.symlink_to(self.runner / "releases" / commit)

    def configure(self, *keys: Authenticator) -> None:
        document = {
            "approvers": [sshsig.key_fingerprint_of(key.approve()) for key in keys],
            "device_id": DEVICE,
            "order": str(self.order),
            "current": str(self.current),
        }
        self.place.config.write_text(json.dumps(document), encoding="utf-8")
        self.place.config.chmod(0o644)

    def text(self, commit: str | None = None, **changed: Any) -> str:
        commit = commit or self.merge
        base, head = _git(self.github, "show", "--no-patch", "--format=%P", commit).split()
        values: dict[str, Any] = {
            "pull": 7,
            "base": base,
            "head": head,
            "tree": _git(self.github, "rev-parse", f"{commit}^{{tree}}"),
            "issued": ISSUED,
            "not_after": ISSUED + timedelta(hours=24),
            "nonce": "0" * 32,
        }
        return text.render(**{**values, **changed})

    def ask(self, commit: str | None = None, *, signed: list[str] | None = None, **changed: Any) -> dict[str, Any]:
        """The order the hub would answer for a release of `commit`, signed by the allowed key."""
        release = self.text(commit)
        order = {
            "device_id": DEVICE,
            "request": text.request_id(release),
            "commit": commit or self.merge,
            "text": release,
            "signatures": [self.key.approve(release.encode())] if signed is None else signed,
        }
        return {**order, **changed}

    def run(self, order: dict[str, Any] | bytes) -> Any:
        self.order.write_bytes(order if isinstance(order, bytes) else json.dumps(order).encode())
        self.confirm()
        return su.run(self.place)

    def confirm(self) -> None:
        """The runner heard from the hub right now that it still names the order."""
        os.utime(self.order, (self.now.timestamp(),) * 2, follow_symlinks=False)

    def calls(self) -> list[Any]:
        """How `runner_update.py` was called."""
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def refused(self, order: dict[str, Any] | bytes, reason: str) -> None:
        """The order ends with the reason, which the hub knows in words; nothing ran and nothing was installed."""
        found = self.run(order)
        assert (found["state"], found["reason"], found["exit"]) == ("failed", reason, None)
        assert reason in update.SENTENCES
        assert self.calls() == []
        assert not self.place.script.exists()
        assert (found["floor"], found["request"]) == (None, None)
        assert self.run(order) is None  # and it is not tried again

    def waits(self, order: dict[str, Any], reason: str) -> None:
        """What stops the order may pass: each run looks again, and only after `RETRY` it ends with the reason."""
        assert self.run(order) is None
        assert not self.place.result.exists()
        self.now += timedelta(seconds=su.RETRY - 1)
        assert self.run(order) is None
        self.now += timedelta(seconds=1)
        found = self.run(order)
        assert (found["state"], found["reason"], found["exit"], found["request"]) == ("failed", reason, None, None)
        assert self.calls() == []
        assert self.run(order) is None


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def test_an_approved_release_is_installed_by_its_own_script_without_a_free_argument(bench: Bench) -> None:
    found = bench.run(bench.ask())
    [(arguments, env, isolated)] = bench.calls()
    assert arguments == ["all", "--commit", bench.merge, "--exact", "--began", repr(bench.place.clock())]
    assert set(env) - {"LC_CTYPE"} == {"PATH", "SUDO_USER"}
    assert isolated == 1
    assert (found["state"], found["reason"], found["exit"], found["floor"]) == ("done", None, 0, bench.merge)
    assert found["runner"] == bench.installed  # the stub switches nothing
    assert stat.S_IMODE(bench.place.result.stat().st_mode) == 0o644
    assert json.loads(bench.place.result.read_bytes()) == found
    assert su.run(bench.place) is None  # the same order again
    assert len(bench.calls()) == 1


def test_without_an_order_or_a_configuration_nothing_happens(bench: Bench) -> None:
    assert su.run(bench.place) is None
    bench.place.config.unlink()
    with pytest.raises(FileNotFoundError):
        bench.run(bench.ask())
    assert bench.calls() == []


# ----------------------------------------------------------------------------------------------------- the signature


def test_no_signature(bench: Bench) -> None:
    bench.refused(bench.ask(signed=[]), "signature_missing")


def _of_another_text(bench: Bench, release: bytes) -> str:
    return bench.key.approve(release.replace(b"nonce 0", b"nonce 1"))


def _altered(bench: Bench, release: bytes) -> str:
    lines = bench.key.approve(release).splitlines()
    lines[-3] = lines[-3][:20] + ("A" if lines[-3][20] != "A" else "B") + lines[-3][21:]
    return "\n".join(lines) + "\n"


def _with_the_allowed_key_named(bench: Bench, release: bytes) -> str:
    """Signed by another key, with the public key of the allowed one inside."""
    return wrap(Authenticator().fresh(release), bench.key.point, text=release)


def _without_a_person(bench: Bench, release: bytes) -> str:
    """The authenticator did not verify the person."""
    signed = bench.key.assertion(sshsig.signed_data(release, sshsig.NS_PRD), flags=0x01)
    return _raw(bench, signed, release)


def _raw(bench: Bench, signed: Any, release: bytes) -> str:
    """The assertion wrapped without the checks of `sshsig.wrap_assertion`: the flags changed inside a good one."""
    good = bench.key.fresh(release)
    armored = wrap(good, bench.key.point, text=release)
    blob = sshsig.blob_of_armored(armored)
    changed = blob.replace(good.authenticator_data[32:37], signed.authenticator_data[32:37])
    return sshsig.armor(changed)


def _garbage(_bench: Bench, _release: bytes) -> str:
    return "-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n"


@pytest.mark.parametrize("make", [_of_another_text, _altered, _with_the_allowed_key_named, _without_a_person, _garbage])
def test_a_wrong_signature(bench: Bench, make: Callable[[Bench, bytes], str]) -> None:
    bench.refused(bench.ask(signed=[make(bench, bench.text().encode())]), "signature_invalid")


def test_a_key_the_operators_did_not_name(bench: Bench) -> None:
    release = bench.text().encode()
    bench.refused(bench.ask(signed=[Authenticator().approve(release)]), "key_not_allowed")


def test_no_wrong_signature_helps_another(bench: Bench) -> None:
    """The allowed key's broken approval and a foreign key's good one are two refusals, never one approval."""
    release = bench.text().encode()
    foreign = Authenticator().approve(release)
    bench.refused(bench.ask(signed=[_of_another_text(bench, release), foreign]), "key_not_allowed")


def test_one_good_approval_among_others_is_enough(bench: Bench) -> None:
    release = bench.text().encode()
    found = bench.run(bench.ask(signed=[Authenticator().approve(release), bench.key.approve(release)]))
    assert found["state"] == "done"


def test_a_key_the_operators_withdrew(bench: Bench) -> None:
    order = bench.ask()
    bench.configure(Authenticator())
    bench.refused(order, "key_not_allowed")


# ------------------------------------------------------------------------------------------------------------ the time


def test_an_expired_approval(bench: Bench) -> None:
    bench.now = ISSUED + timedelta(hours=24)
    bench.refused(bench.ask(), "approval_expired")


def test_an_approval_that_expires_during_the_checks(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = su.fetch

    def slow(*args: Any) -> None:
        fetch(*args)
        bench.now = ISSUED + timedelta(hours=24)

    monkeypatch.setattr(su, "fetch", slow)
    bench.now = ISSUED + timedelta(hours=24) - timedelta(seconds=30)
    found = bench.run(bench.ask())
    assert (found["state"], found["reason"], found["floor"]) == ("failed", "approval_expired", None)
    assert bench.calls() == []


def test_an_approval_from_the_future(bench: Bench) -> None:
    bench.now = ISSUED - su.SKEW - timedelta(seconds=su.RETRY + 1)
    bench.waits(bench.ask(), "approval_future")


def test_a_clock_that_is_right_again_ends_no_order(bench: Bench) -> None:
    bench.now = ISSUED - timedelta(days=9)
    assert bench.run(bench.ask()) is None
    bench.now = NOW
    assert bench.run(bench.ask())["state"] == "done"


def test_a_time_that_is_corrected_ends_no_order_early(bench: Bench) -> None:
    """The time jumps an hour ahead between two runs a minute apart: the order waited for a minute, not an hour."""
    order = {**bench.ask(), "commit": "d" * 40}
    assert bench.run(order) is None
    bench.corrected = 3600
    bench.now += timedelta(seconds=3660)
    assert bench.run(order) is None
    bench.now += timedelta(seconds=su.RETRY - 60)
    assert bench.run(order)["reason"] == "fetch_failed"


def test_a_note_from_before_the_last_start_of_the_device_counts_from_now(bench: Bench) -> None:
    order = {**bench.ask(), "commit": "d" * 40}
    assert bench.run(order) is None
    bench.corrected = bench.now.timestamp() - 30  # its clock began anew
    bench.now += timedelta(seconds=su.RETRY)
    bench.corrected += su.RETRY
    assert bench.run(order) is None
    assert json.loads(bench.place.waiting.read_bytes())["since"] == 30


def test_an_approval_that_runs_out_during_the_checks_starts_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The download may take minutes: the approval must still count when the installation starts."""
    checked = su.check

    def slow(*args: Any) -> Any:
        found = checked(*args)
        bench.now = ISSUED + timedelta(hours=24)
        bench.confirm()  # the hub still names the order
        return found

    monkeypatch.setattr(su, "check", slow)
    bench.now = ISSUED + timedelta(hours=24) - timedelta(minutes=5)
    found = bench.run(bench.ask())
    assert (found["state"], found["reason"], found["floor"]) == ("failed", "approval_expired", None)
    assert bench.calls() == []


def test_the_last_second_of_an_approval_counts(bench: Bench) -> None:
    bench.now = ISSUED + timedelta(hours=24) - timedelta(seconds=1)
    assert bench.run(bench.ask())["state"] == "done"


# ------------------------------------------------------------------------------------------------ the commit, the tree


def test_another_commit(bench: Bench) -> None:
    """The head is on GitHub and holds what is installed, but it is not the approved merge."""
    bench.refused({**bench.ask(), "commit": bench.head}, "commit_mismatch")


def test_a_merge_of_other_parents(bench: Bench) -> None:
    other = bench.commit("other", bench.head, bench.base)
    bench.refused({**bench.ask(), "commit": other}, "commit_mismatch")


def test_another_tree(bench: Bench) -> None:
    """The same parents with other files."""
    other = bench.commit("other-files", bench.base, bench.head)
    assert _git(bench.github, "show", "--no-patch", "--format=%P", other) == f"{bench.base} {bench.head}"
    bench.refused({**bench.ask(), "commit": other}, "tree_mismatch")


def test_a_commit_github_does_not_have(bench: Bench) -> None:
    bench.waits({**bench.ask(), "commit": "d" * 40}, "fetch_failed")


@pytest.mark.parametrize("hangs", ["ssh-keygen", "show", "merge-base", "a merge-base that cannot tell"])
def test_a_check_without_an_answer_refuses_nothing(bench: Bench, monkeypatch: pytest.MonkeyPatch, hangs: str) -> None:
    """A command that hung or was ended says nothing of the signature, the commit or the installed release."""
    command = su.command

    def silent(place: Any, argv: Any, stdin: bytes = b"") -> Any:
        if hangs.startswith("a ") and "merge-base" in argv:
            return subprocess.CompletedProcess(argv, 128, b"", b"fatal")
        if any(str(word).endswith(hangs) for word in argv):
            return subprocess.CompletedProcess(argv, su.TIMED_OUT if hangs == "show" else -9, b"", b"")
        return command(place, argv, stdin)

    order = bench.ask()
    with monkeypatch.context() as patched:
        patched.setattr(su, "command", silent)
        assert bench.run(order) is None
        bench.now += timedelta(seconds=su.RETRY)
        damaged = hangs.startswith("a ")
        assert bench.run(order)["reason"] == ("fetch_failed" if damaged else "check_unanswered")
        assert not (damaged and bench.place.repo.exists())  # a clone that may be damaged is made anew
    bench.place.result.unlink()
    assert bench.run(order)["state"] == "done"


def test_a_fault_of_a_file_before_the_update_ends_no_order(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full disk for a moment: the order waits, and a service that cannot even note that is not ready."""
    write, full = su.write_file, [bench.place.script]

    def wrote(path: Path, content: bytes, mode: int) -> None:
        if path in full:
            raise OSError("no space")
        write(path, content, mode)

    monkeypatch.setattr(su, "write_file", wrote)
    order = bench.ask()
    assert bench.run(order) is None
    full.append(bench.place.waiting)
    bench.place.waiting.unlink()
    with pytest.raises(OSError, match="no space"):
        bench.run(order)
    full[:] = [bench.place.result]
    assert bench.run(order) is None
    assert bench.calls() == []
    full.clear()
    assert bench.run(order)["state"] == "done"


@pytest.mark.parametrize("passes", [True, False])
def test_the_result_of_an_update_is_stored_in_more_than_one_try(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, passes: bool
) -> None:
    write, fails = su.write_file, [1] if passes else [1] * su.STORE_TRIES

    def wrote(path: Path, content: bytes, mode: int) -> None:
        if path == bench.place.result and b'"done"' in content and fails:
            fails.pop()
            raise OSError("no space")
        write(path, content, mode)

    monkeypatch.setattr(su, "write_file", wrote)
    if passes:
        assert bench.run(bench.ask())["state"] == "done"
    else:
        with pytest.raises(OSError, match="no space"):
            bench.run(bench.ask())
    assert json.loads(bench.place.result.read_bytes())["state"] == ("done" if passes else "started")


@pytest.mark.parametrize("change", ["keys", "floor"])
def test_a_configuration_that_changed_during_the_checks_starts_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """An operator withdrew the key, or installed a newer release, after the service had read its configuration."""
    checked, order = su.check, bench.ask()
    newer = bench.commit("newer", bench.merge, bench.commit("next", bench.head))

    def slow(*args: Any) -> Any:
        found = checked(*args)
        if change == "keys":
            bench.configure(Authenticator())
        else:
            su.write_file(bench.place.floor, newer.encode(), 0o644)
        return found

    with monkeypatch.context() as patched:
        patched.setattr(su, "check", slow)
        assert bench.run(order) is None
    assert not bench.place.result.exists()
    reason = "key_not_allowed" if change == "keys" else "older_than_installed"
    assert bench.run(order)["reason"] == reason
    assert bench.calls() == []


def _busy(bench: Bench) -> dict[str, Any]:
    line = "release.red phase=all reason=busy exit=1"
    return bench.ask(bench.commit("busy", bench.base, bench.head, code=1, line=line))


@pytest.mark.parametrize(
    ("change", "reason", "pauses"),
    [
        ("the approval ran out", "approval_expired", 1),
        ("a key was taken off the list", "key_not_allowed", 1),
        ("a newer release was started", "older_than_installed", 1),
        ("a person went back to an older release", "busy", 1),
        ("the approval was withdrawn", "signature_missing", 1),
        ("another order", "busy", 1),
        ("no order", "busy", su.BUSY_TRIES),
        ("an order nobody confirms", "busy", su.BUSY_TRIES),
        ("a configuration nobody can trust", "busy", su.BUSY_TRIES),
    ],
)
def test_an_update_that_waited_is_checked_again_before_it_starts(
    bench: Bench, change: str, reason: str, pauses: int
) -> None:
    """What held when the order was admitted changed while another release run held the device: no second start."""
    order, seen = _busy(bench), []
    newer = bench.commit("newer", order["commit"], bench.commit("next", bench.head))

    def pause(_seconds: float) -> None:
        seen.append(1)
        if len(seen) > 1:
            return
        if change == "the approval ran out":
            bench.now = ISSUED + timedelta(hours=24)
            bench.confirm()
        elif change == "a key was taken off the list":
            bench.configure(Authenticator())
        elif change == "a newer release was started":
            su.write_file(bench.place.floor, newer.encode(), 0o644)
        elif change == "a person went back to an older release":
            su.write_file(bench.place.floor, bench.before.encode(), 0o644)
        elif change == "the approval was withdrawn":
            bench.order.write_text(json.dumps({**order, "signatures": []}), encoding="utf-8")
            bench.confirm()
        elif change == "another order":
            bench.order.write_text(json.dumps(bench.ask(bench.merge)), encoding="utf-8")
            bench.confirm()
        elif change == "no order":
            bench.order.unlink()
        elif change == "an order nobody confirms":
            bench.now += su.FRESH + timedelta(seconds=1)
        else:
            bench.place.config.chmod(0o666)

    bench.place.sleep = pause
    found = bench.run(order)
    assert (found["state"], found["reason"], len(seen)) == ("failed", reason, pauses)
    assert found["exit"] == (1 if reason == "busy" else None)
    assert len(bench.calls()) == 1
    assert not bench.place.owed.exists()


def test_an_order_that_is_confirmed_again_while_the_update_waits_is_carried_out(bench: Bench) -> None:
    order, seen = _busy(bench), []

    def pause(_seconds: float) -> None:
        seen.append(1)
        if len(seen) == 1:
            bench.now += su.FRESH + timedelta(seconds=1)  # the runner lost the hub for a while
        else:
            bench.confirm()
            bench.place.script.write_text("", encoding="utf-8")  # the other run ended

    bench.place.sleep = pause
    assert bench.run(order)["state"] == "done"
    assert len(seen) == 2


@pytest.mark.parametrize("before", [False, True])
def test_an_update_whose_process_cannot_start_is_tried_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, before: bool
) -> None:
    """No memory for a moment: nothing ran, so the start that was written down is taken back."""
    with pytest.raises(su.NotStarted):
        su.bounded(["/nowhere"], {}, Path("/"), 1)
    if before:
        assert bench.run(bench.ask())["state"] == "done"
        bench.place.lock = bench.place.base  # the look at the runner stays open
        bench.place.owed.touch()
    stored = bench.place.result.read_bytes() if before else None
    order = bench.ask(bench.commit("newer", bench.merge, bench.commit("next", bench.head)))
    started: list[Any] = []

    def none(*args: Any) -> Any:
        if args[3] != su.INSTALL_S:
            return BOUNDED(*args)
        started.append(json.loads(bench.place.result.read_bytes())["state"])
        raise su.NotStarted

    with monkeypatch.context() as patched:
        patched.setattr(su, "bounded", none)
        assert bench.run(order) is None
        assert started == ["started"]
        assert bench.place.owed.exists() is before
        assert (bench.place.result.read_bytes() if bench.place.result.exists() else None) == stored
    assert bench.run(order)["state"] == "done"


def test_an_approval_that_runs_out_while_the_start_is_written_down_starts_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk is full for a moment and the second try comes too late: root installs nothing any more."""
    write, order, end = su.write_file, bench.ask(), ISSUED + timedelta(hours=24)
    bench.now, fails = end - timedelta(seconds=3), [1]

    def wrote(path: Path, content: bytes, mode: int) -> None:
        if path == bench.place.result and b'"started"' in content and fails:
            fails.pop()
            raise OSError("no space")
        write(path, content, mode)

    def pause(seconds: float) -> None:
        bench.now += timedelta(seconds=seconds)

    bench.place.sleep = pause
    monkeypatch.setattr(su, "write_file", wrote)
    found = bench.run(order)
    assert bench.now >= end
    assert (found["state"], found["reason"], found["exit"]) == ("failed", "approval_expired", None)
    assert (found["request"], found["floor"], bench.calls()) == (None, None, [])
    assert not bench.place.owed.exists()


@pytest.mark.parametrize("change", ["keys", "floor", "unreadable"])
def test_a_configuration_that_changed_while_the_start_was_written_down_starts_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    store, order = su.store_result, bench.ask()

    def stores(place: Any, result: Any, *tries: int) -> None:
        store(place, result, *tries)
        if result["state"] == "started" and change == "keys":
            bench.configure(Authenticator())
        elif result["state"] == "started" and change == "floor":
            su.write_file(bench.place.floor, bench.before.encode(), 0o644)
        elif result["state"] == "started":
            bench.place.config.chmod(0o666)

    with monkeypatch.context() as patched:
        patched.setattr(su, "store_result", stores)
        assert bench.run(order) is None
    assert (bench.calls(), bench.place.owed.exists(), bench.place.result.exists()) == ([], False, False)


def test_an_approval_that_runs_out_after_the_last_check_of_a_later_try_starts_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last file read before the second try takes longer than the approval lasts."""
    order, load, waited = _busy(bench), su.load_floor, []

    def pause(_seconds: float) -> None:
        waited.append(0)

    def slow(place: Any) -> Any:
        found = load(place)
        if waited:
            waited[0] += 1
            if waited[0] == 3:  # `ready` reads it twice, `again` once more after that
                bench.now = ISSUED + timedelta(hours=24)
        return found

    bench.place.sleep = pause
    monkeypatch.setattr(su, "load_floor", slow)
    found = bench.run(order)
    assert (found["state"], found["reason"], found["request"]) == ("failed", "approval_expired", order["request"])
    assert (len(bench.calls()), waited, bench.place.owed.exists()) == (1, [3], False)


@pytest.mark.parametrize("change", ["approval", "time"])
def test_the_last_look_before_the_first_start_takes_the_start_back(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    still, order = su.still, bench.ask()

    def slow(*args: Any) -> bool:
        counts: bool = still(*args)
        if change == "approval":
            bench.now = ISSUED + timedelta(hours=24)
        else:
            bench.place.began -= su.INSTALL_S
        return counts

    monkeypatch.setattr(su, "still", slow)
    found = bench.run(order)
    reason = "approval_expired" if change == "approval" else "update_timeout"
    assert (found["state"], found["reason"], found["request"]) == ("failed", reason, None)
    assert (found["floor"], bench.calls(), bench.place.owed.exists()) == (None, [], False)


def test_a_try_without_time_left_starts_no_process(bench: Bench) -> None:
    order = _busy(bench)

    def pause(_seconds: float) -> None:
        bench.now += timedelta(seconds=su.INSTALL_S)
        bench.confirm()

    bench.place.sleep = pause
    found = bench.run(order)
    assert (found["state"], found["reason"], len(bench.calls())) == ("failed", "update_timeout", 1)


def test_the_release_a_command_noted_goes_to_every_try(bench: Bench) -> None:
    """`runner_update.py` compares it under the lock (`update_floor`)."""
    su.write_file(bench.place.floor, bench.installed.encode(), 0o644)
    assert bench.run(bench.ask())["state"] == "done"
    [(arguments, _, _)] = bench.calls()
    assert arguments[-2:] == ["--floor", bench.installed]


def test_a_first_start_that_never_happened_is_taken_back_after_a_fault(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first order of a device: no older result to write back, and the new one cannot be removed at once."""
    unlink, order, fails = Path.unlink, bench.ask(), [1] * 5

    def unlinks(path: Path, missing_ok: bool = False) -> None:
        if path == bench.place.result and path.exists() and fails:
            fails.pop()
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    def none(*args: Any) -> Any:
        if args[3] != su.INSTALL_S:
            return BOUNDED(*args)
        raise su.NotStarted

    with monkeypatch.context() as patched:
        patched.setattr(su, "bounded", none)
        patched.setattr(Path, "unlink", unlinks)
        assert bench.run(order) is None
    assert (fails, bench.place.result.exists()) == ([], False)
    assert bench.run(order)["state"] == "done"


def test_the_clock_of_the_service_counts_the_time_a_device_sleeps() -> None:
    first = time.clock_gettime(time.CLOCK_MONOTONIC_RAW)
    assert first <= su.Place().clock() <= time.clock_gettime(time.CLOCK_MONOTONIC_RAW)


def test_every_try_of_an_update_shares_the_time_from_its_first_start(bench: Bench) -> None:
    """The hub counts 70 minutes from the first start; a try after a wait must not count its hour anew."""
    order, began = _busy(bench), bench.place.clock()

    def pause(seconds: float) -> None:
        bench.now += timedelta(seconds=seconds)
        bench.confirm()

    bench.place.sleep = pause
    assert bench.run(order)["reason"] == "busy"
    given = [arguments[arguments.index("--began") + 1] for arguments, _, _ in bench.calls()]
    assert given == [repr(began)] * (su.BUSY_TRIES + 1)
    assert su.left(bench.place) == su.INSTALL_S - su.BUSY_TRIES * su.BUSY_PAUSE_S
    bench.now += timedelta(seconds=su.INSTALL_S)
    assert su.left(bench.place) == 0


@pytest.mark.parametrize("fault", ["owed", "result"])
def test_a_fault_of_a_file_after_a_process_that_could_not_start_ends_no_order(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Nothing ran, so the order stays open, also when the note of the start cannot be removed at once."""
    unlink, write, order = Path.unlink, su.write_file, bench.ask()
    assert bench.run({**order, "device_id": OTHER_DEVICE})["reason"] == "other_device"
    stored, fails = bench.place.result.read_bytes(), [1] * 5

    def unlinks(path: Path, missing_ok: bool = False) -> None:
        if fault == "owed" and path == bench.place.owed and path.exists():
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    def wrote(path: Path, content: bytes, mode: int) -> None:
        if fault == "result" and path == bench.place.result and b'"started"' not in content and fails:
            fails.pop()
            raise OSError("no space")
        write(path, content, mode)

    def none(*args: Any) -> Any:
        if args[3] != su.INSTALL_S:
            return BOUNDED(*args)
        raise su.NotStarted

    with monkeypatch.context() as patched:
        patched.setattr(su, "bounded", none)
        patched.setattr(Path, "unlink", unlinks)
        patched.setattr(su, "write_file", wrote)
        assert bench.run(order) is None
    assert bench.place.result.read_bytes() == stored
    assert bench.run(order)["state"] == "done"


def test_a_green_update_stays_green_when_its_note_cannot_be_removed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = Path.unlink

    def unlinks(path: Path, missing_ok: bool = False) -> None:
        if path == bench.place.owed and path.exists():
            raise PermissionError
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", unlinks)
        assert bench.run(bench.ask())["state"] == "done"
    assert bench.place.owed.exists()  # one look at the runner more in the next run


def test_a_process_that_started_is_followed_also_when_its_input_cannot_be_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = su.tempfile.TemporaryFile

    class Given:
        def __init__(self) -> None:
            self.file = made()

        def __getattr__(self, name: str) -> Any:
            return getattr(self.file, name)

        def close(self) -> None:
            self.file.close()
            raise OSError("late fault")

    monkeypatch.setattr(su.tempfile, "TemporaryFile", Given)
    done = su.bounded(["/bin/cat"], {}, Path("/"), 10, b"read")
    assert (done.returncode, done.stdout) == (0, b"read")


def test_an_update_whose_process_never_starts_ends_with_the_reason(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def none(*args: Any) -> Any:
        if args[3] != su.INSTALL_S:
            return BOUNDED(*args)
        raise su.NotStarted

    monkeypatch.setattr(su, "bounded", none)
    bench.waits(bench.ask(), "start_failed")


@pytest.mark.parametrize("before", [False, True])
def test_an_order_that_is_taken_away_at_the_start_is_not_started(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, before: bool
) -> None:
    """The runner took it away to report a failure (`release_order.withdraw`): the hub calls the order failed."""
    if before:
        assert bench.run({**bench.ask(), "device_id": OTHER_DEVICE})["reason"] == "other_device"
    stored = bench.place.result.read_bytes() if before else None
    store, order = su.store_result, bench.ask()

    def stores(place: Any, result: Any, *tries: int) -> None:
        store(place, result, *tries)
        if result["state"] == "started":
            bench.order.unlink()

    with monkeypatch.context() as patched:
        patched.setattr(su, "store_result", stores)
        assert bench.run(order) is None
    assert bench.calls() == []
    assert not bench.place.owed.exists()
    assert (bench.place.result.read_bytes() if bench.place.result.exists() else None) == stored
    assert bench.run(order)["state"] == "done"


@pytest.mark.parametrize("ends", [True, False])
def test_an_update_waits_for_another_release_run(bench: Bench, monkeypatch: pytest.MonkeyPatch, ends: bool) -> None:
    line = "release.red phase=all reason=busy exit=1"
    merge = bench.commit("busy", bench.base, bench.head, code=1, line=line)
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if ends and len(pauses) == 2:
            bench.place.script.write_text("", encoding="utf-8")  # the other run ended: this one is green

    bench.place.sleep = pause
    found = bench.run(bench.ask(merge))
    assert (found["state"], found["reason"], found["exit"]) == (("done", None, 0) if ends else ("failed", "busy", 1))
    assert pauses == [su.BUSY_PAUSE_S] * (2 if ends else su.BUSY_TRIES)
    assert not bench.place.owed.exists()


def test_an_update_that_goes_on_without_its_service_is_not_called_interrupted(bench: Bench) -> None:
    """It holds the release lock: what became of it is known only when it ended, and no other order starts before."""
    bench.run(bench.ask())
    done = json.loads(bench.place.result.read_bytes())
    su.store_result(bench.place, {**done, "state": "started"})
    held = os.open(bench.place.lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    assert su.run(bench.place) is None
    assert json.loads(bench.place.result.read_bytes())["state"] == "started"
    os.close(held)
    assert su.run(bench.place)["reason"] == "interrupted"


# ------------------------------------------------------------------------------------------- an older release, a replay


def test_an_older_release_than_the_installed_one(bench: Bench) -> None:
    """The replay of an approval that was valid once: its commit does not hold what is installed now."""
    newer = bench.commit("newer", bench.merge, bench.head)
    bench.switch(newer)
    bench.refused(bench.ask(), "older_than_installed")


def test_an_installed_commit_from_another_line(bench: Bench) -> None:
    bench.switch(bench.commit("elsewhere", bench.before))
    bench.refused(bench.ask(), "older_than_installed")


def test_a_runner_account_that_moves_current_back_opens_no_way_to_an_older_release(bench: Bench) -> None:
    """The last commit this service installed is root's own word (`floor`)."""
    newer = bench.commit("newer", bench.merge, bench.commit("next", bench.head))
    assert bench.run(bench.ask(newer))["state"] == "done"
    bench.switch(bench.installed)
    found = bench.run(bench.ask())
    assert (found["state"], found["reason"], found["floor"]) == ("failed", "older_than_installed", newer)
    assert [arguments[2] for arguments, _env, _isolated in bench.calls()] == [newer]


def test_a_release_command_opens_no_way_to_an_older_release(bench: Bench) -> None:
    """An operator installs a newer release by hand; the runner account moves `current` back and writes an approval
    again that is still valid. The release command's own note (`Place.floor`) holds."""
    older = bench.ask()
    newer = bench.commit("newer", bench.merge, bench.commit("next", bench.head))
    bench.place.floor.write_text(newer, encoding="ascii")
    bench.place.floor.chmod(0o644)
    bench.switch(bench.installed)
    bench.refused(older, "older_than_installed")
    assert bench.run(bench.ask(newer))["state"] == "done"


@pytest.mark.parametrize("content", ["", "main", "A" * 40, "\u00e9"])
def test_a_note_of_the_release_command_that_names_no_commit_stops_the_service(bench: Bench, content: str) -> None:
    bench.place.floor.write_text(content, encoding="utf-8")
    bench.place.floor.chmod(0o644)
    with pytest.raises(ValueError, match=r"floor|ascii"):
        bench.run(bench.ask())
    assert bench.calls() == []


@pytest.mark.parametrize("ending", ["red", "interrupted"])
def test_an_update_that_did_not_end_well_opens_no_way_to_an_older_release(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """A was installed and B failed after its switch: A's approval is still valid and brings A back never."""
    older = bench.ask()
    assert bench.run(older)["state"] == "done"
    line = "release.red commit=x phase=images reason=claude_install exit=4"
    newer = bench.commit("newer", bench.merge, bench.commit("next", bench.head), code=4, line=line)
    if ending == "interrupted":
        with monkeypatch.context() as patched:
            patched.setattr(su, "install", functools.partial(_raise, KeyboardInterrupt()))
            with pytest.raises(KeyboardInterrupt):
                bench.run(bench.ask(newer))
        assert su.run(bench.place)["reason"] == "interrupted"
    else:
        assert bench.run(bench.ask(newer))["exit"] == 4
    count = len(bench.calls())
    bench.switch(bench.installed)
    found = bench.run(older)
    assert (found["state"], found["reason"], found["floor"]) == ("failed", "older_than_installed", newer)
    assert len(bench.calls()) == count


def test_an_installed_release_that_is_no_commit(bench: Bench) -> None:
    bench.current.unlink()
    bench.current.symlink_to("releases/not-a-commit")
    bench.refused(bench.ask(), "installed_unknown")


def test_an_installed_release_that_cannot_be_read_may_be_readable_again(bench: Bench) -> None:
    bench.current.unlink()
    bench.waits(bench.ask(), "installed_unknown")


def test_a_device_that_cannot_read_for_a_moment_refuses_no_order(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patched:
        read = su.read_open

        def fails(handle: int, owner: int, shared: int) -> Any:
            if shared:
                return read(handle, owner, shared)
            os.close(handle)
            raise OSError(errno.EIO, "input/output error")

        patched.setattr(su, "read_open", fails)
        assert bench.run(bench.ask()) is None
    assert not bench.place.result.exists()
    assert bench.run(bench.ask())["state"] == "done"


def test_a_confirmation_from_the_future_confirms_nothing(bench: Bench) -> None:
    """The clock was set back since: how old the confirmation is cannot be told."""
    bench.now += timedelta(hours=1)
    bench.order.write_text(json.dumps(bench.ask()), encoding="utf-8")
    bench.confirm()
    bench.now -= timedelta(hours=1)
    assert su.run(bench.place) is None
    assert not bench.place.result.exists()


def test_the_same_release_is_never_installed_twice(bench: Bench) -> None:
    order = bench.ask()
    assert bench.run(order)["state"] == "done"
    stored = bench.place.result.read_bytes()
    again = {**order, "signatures": [bench.key.approve(order["text"].encode())]}
    assert bench.run(again) is None  # the same request with other approvals keeps its result
    assert bench.place.result.read_bytes() == stored
    assert json.loads(stored)["request"] == order["request"]
    assert bench.run({**order, "device_id": OTHER_DEVICE})["request"] is None  # another order in between
    found = bench.run(again)
    assert (found["state"], found["reason"], found["request"]) == ("failed", "already_run", None)
    assert len(bench.calls()) == 1


def test_an_order_the_hub_no_longer_names_is_left(bench: Bench) -> None:
    """The runner lost the hub: the hub may have given the update up, so nothing starts until it names it again."""
    order = bench.ask()
    bench.order.write_text(json.dumps(order), encoding="utf-8")
    bench.confirm()
    bench.now += su.FRESH + timedelta(seconds=1)
    assert su.run(bench.place) is None
    assert not bench.place.result.exists()
    bench.confirm()
    assert su.run(bench.place)["state"] == "done"


@pytest.mark.parametrize("change", ["gone", "stale", "other"])
def test_an_order_given_up_during_the_checks_is_not_started(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    checked = su.check

    def slow(*args: Any) -> Any:
        found = checked(*args)
        if change == "gone":
            bench.order.unlink()
        elif change == "stale":
            bench.now += su.FRESH + timedelta(seconds=1)
        else:
            bench.order.write_text("{}", encoding="utf-8")
            bench.confirm()
        return found

    monkeypatch.setattr(su, "check", slow)
    assert bench.run(bench.ask()) is None
    assert bench.calls() == []
    assert not bench.place.result.exists()


def test_every_try_of_a_fetch_ends_before_the_hub_gives_the_order_up() -> None:
    last = su.RETRY + 60 + su.COMMAND_S  # the last try begins a minute after one that still waited
    assert last + 2 * 60 < update.SERVE_MAX.total_seconds()  # two minutes until the service looked
    assert update.SERVE_MAX + su.FRESH < update.START_MAX


OWN_SESSION = "import pathlib, subprocess, sys; c = subprocess.Popen(['sleep', '60'], start_new_session=True); "
OWN_SESSION += "pathlib.Path(sys.argv[1]).write_text(str(c.pid)); c.wait()"
LEFT_ALONE = OWN_SESSION.replace("c.wait()", "__import__('time').sleep(1.5)")
"""Its child leads a session of its own and lives on when it ends, as a process whose parent is init then."""


@pytest.mark.parametrize("kind", ["its group", "own session", "left alone"])
def test_a_command_that_hangs_ends_with_every_process_it_started(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """`git` fetches in processes of its own, and a health probe of `runner_update.py` leads its own session: none of
    them goes on after the limit, also when the one that started it ended before."""
    monkeypatch.setattr(su, "COMMAND_S", 3)
    monkeypatch.setattr(su, "LOOK_S", 0.2)
    child = bench.place.base / "child"
    argv = {
        "its group": ["/bin/sh", "-c", f"sleep 60 & echo $! > '{child}'; wait"],
        "own session": [sys.executable, "-c", OWN_SESSION, str(child)],
        "left alone": ["/bin/sh", "-c", '"$@"; sleep 60', "sh", sys.executable, "-c", LEFT_ALONE, str(child)],
    }
    done = su.command(bench.place, argv[kind])
    assert done.returncode == 124
    pid = int(child.read_text())
    for _ in range(100):  # init takes the killed child over and ends it
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):  # also when it goes while the file is read
            return
        if state == "Z":
            return
        time.sleep(0.05)
    pytest.fail("the child lives on")


def test_a_number_that_belongs_to_another_process_by_now_is_not_ended() -> None:
    with subprocess.Popen(["/bin/sleep", "60"]) as other:
        began = su.descendants(os.getpid(), {})[other.pid]
        nobody = 2**22 + 1  # above every process number
        assert su.descendants(nobody, {other.pid: began}) == {other.pid: began}
        assert su.descendants(nobody, {other.pid: "Thu Jan 1 00:00:00 1970"}) == {}
        other.kill()


def test_a_number_that_changes_hands_before_the_signal_is_not_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """The noted process ended after the last look, and another one has its number: it is stopped for a moment, seen to
    be another one, and goes on."""
    look = su.descendants
    with (
        subprocess.Popen(["/bin/sleep", "60"], start_new_session=True) as root,
        subprocess.Popen(["/bin/sleep", "60"], start_new_session=True) as other,
    ):
        looks = [{other.pid: "Thu Jan 1 00:00:00 1970"}]
        monkeypatch.setattr(su, "descendants", lambda *args: looks.pop() if looks else look(*args))
        su.end(root.pid, {})
        assert root.wait(10) == -9
        state = Path(f"/proc/{other.pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        assert other.poll() is None
        assert state in "RSD"  # it runs or sleeps, and is not stopped (T)
        other.kill()


def test_every_process_gets_one_deadly_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once a process was killed its number is free for another one: the members of the group get only the group's
    signal, and that is the last one."""
    script = "sleep 60 & echo $!; exec sleep 60"
    with (
        subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True, stdout=subprocess.PIPE, text=True) as root,
        subprocess.Popen(["/bin/sleep", "60"], start_new_session=True) as outside,
    ):
        assert root.stdout is not None
        member = int(root.stdout.readline())
        seen = {pid: su.descendants(os.getpid(), {})[pid] for pid in (member, outside.pid)}
        sent: list[tuple[str, int]] = []
        kill, killpg = os.kill, os.killpg

        def one(pid: int, number: int) -> None:
            if number == signal.SIGKILL:
                sent.append(("process", pid))
            kill(pid, number)

        def group(pid: int, number: int) -> None:
            if number == signal.SIGKILL:
                sent.append(("group", pid))
            killpg(pid, number)

        monkeypatch.setattr(su.os, "kill", one)
        monkeypatch.setattr(su.os, "killpg", group)
        su.end(root.pid, seen)
        assert sent == [("process", outside.pid), ("group", root.pid)]
        assert (root.wait(10), outside.wait(10)) == (-9, -9)


def test_the_commands_of_one_round_of_checks_share_their_time(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow fetch and a slow file after it do not take the limit of a command each."""
    given: list[float] = []
    monkeypatch.setattr(su, "bounded", lambda *args: given.append(args[3]))
    with su.within(bench.place, 100):
        su.command(bench.place, ["one"])
        bench.place.limit -= 60
        su.command(bench.place, ["two"])
        bench.place.limit -= 60
        su.command(bench.place, ["three"])
    su.command(bench.place, ["four"])
    assert [round(seconds) for seconds in given] == [100, 40, 0, su.COMMAND_S]
    monkeypatch.undo()
    limits: list[Any] = []
    monkeypatch.setattr(su, "fetch", lambda place, _commit: limits.append(place.limit))
    bench.run(bench.ask())
    assert limits != [None]


def test_what_a_command_reads_and_writes_is_whole_when_it_is_looked_at_meanwhile(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(su, "LOOK_S", 0.1)
    sent = b"x" * 300_000
    done = su.command(bench.place, ["/bin/sh", "-c", "sleep 0.5; cat; echo end"], stdin=sent)
    assert (done.returncode, done.stdout) == (0, sent + b"end\n")


@pytest.mark.parametrize("error", [OSError("no ps"), subprocess.TimeoutExpired("ps", 1)])
def test_a_command_that_hangs_ends_with_its_group_when_the_processes_cannot_be_listed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(su, "COMMAND_S", 1)

    def no_list(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(su.subprocess, "run", no_list)
    began = time.monotonic()
    assert su.command(bench.place, ["/bin/sh", "-c", "sleep 60 & wait"]).returncode == su.TIMED_OUT
    assert time.monotonic() - began < su.KILLED_S  # the output closed: the child of the group is gone too


def test_the_limit_of_a_running_command_counts_the_time_the_device_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """`time.monotonic` stands still while a Mac sleeps; the update that slept two hours has none left."""
    slept, clock, look = [0.0], time.monotonic, su.descendants

    def sleeps(*args: Any) -> Any:
        slept[0] = 7200.0
        return look(*args)

    monkeypatch.setattr(su, "LOOK_S", 0.1)
    monkeypatch.setattr(su, "uptime", lambda: clock() + slept[0])
    monkeypatch.setattr(su, "descendants", sleeps)
    assert su.bounded(["/bin/sleep", "5"], {}, Path("/"), 3600) is None


def test_the_limit_of_a_command_counts_the_time_its_start_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac sleeps between the call and the process: no new two hours begin with it."""
    slept, clock, opened = [0.0], time.monotonic, su.tempfile.TemporaryFile

    def sleeps() -> Any:
        slept[0] = 7200.0
        return opened()

    monkeypatch.setattr(su, "uptime", lambda: clock() + slept[0])
    monkeypatch.setattr(su.tempfile, "TemporaryFile", sleeps)
    assert su.bounded(["/bin/sleep", "5"], {}, Path("/"), 3600) is None


def test_a_clone_whose_making_or_fetch_failed_is_made_anew(bench: Bench) -> None:
    broken = bench.place.git
    bench.place.git = "/usr/bin/false"
    assert bench.run(bench.ask()) is None
    assert [path.name for path in bench.place.base.iterdir() if "repo" in path.name] == []
    bench.place.git = broken
    unknown = {**bench.ask(), "commit": "d" * 40}
    assert bench.run(unknown) is None
    assert bench.place.repo.exists()  # once may be the network
    assert bench.run(unknown) is None
    assert [path.name for path in bench.place.base.iterdir() if "repo" in path.name] == []
    assert bench.run(bench.ask())["state"] == "done"
    kept = _git(bench.place.repo, "--git-dir", str(bench.place.repo), "rev-parse", su.KEPT)
    assert kept == bench.merge


# --------------------------------------------------------------------------------------------------- the order itself


def test_an_order_for_another_device(bench: Bench) -> None:
    bench.refused({**bench.ask(), "device_id": OTHER_DEVICE}, "other_device")


def _changed(bench: Bench, **fields: Any) -> dict[str, Any]:
    return {**bench.ask(), **fields}


@pytest.mark.parametrize(
    "make",
    [
        lambda bench: b"not json",
        lambda bench: b"[]",
        lambda bench: _changed(bench, arguments=["--set", "REPO_URL=https://example.com"]),
        lambda bench: {name: value for name, value in bench.ask().items() if name != "signatures"},
        lambda bench: _changed(bench, commit="main"),
        lambda bench: _changed(bench, commit="--upload-pack=touch"),
        lambda bench: _changed(bench, request="0" * 64),
        lambda bench: _changed(bench, device_id="../x"),
        lambda bench: _changed(bench, signatures="x"),
        lambda bench: _changed(bench, signatures=["x"] * (su.MAX_SIGNATURES + 1)),
        lambda bench: _changed(bench, text=7),
        lambda bench: _changed(bench, text="\u00e9"),
    ],
)
def test_an_order_of_another_form(bench: Bench, make: Callable[[Bench], Any]) -> None:
    bench.refused(make(bench), "order_invalid")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("branch main", "branch develop"),
        ("repository DFXswiss/agent", "repository example-org/agent"),
        ("target agent-core/agent-hub", "target other/other"),
        ("dfx-agent-release-v1", "dfx-deploy-approval-v1"),
        ("nonce ", "nonce  "),
        ("not-after 2026-12-26T10:00:00Z", "not-after 2026-12-26T10:00:01Z"),
        ("not-after 2026-12-26T10:00:00Z", "not-after 2026-12-25T10:00:00Z"),
        ("pull 7\n", ""),
    ],
)
def test_a_text_that_is_no_release_of_this_platform(bench: Bench, old: str, new: str) -> None:
    """Also when an allowed key signed exactly this text."""
    release = bench.text()
    assert old in release
    release = release.replace(old, new)
    signed = [bench.key.approve(release.encode())]
    order = bench.ask(signed=signed, text=release, request=text.request_id(release))
    bench.refused(order, "order_invalid")


@pytest.mark.parametrize("make", [lambda path: path.mkdir(), lambda path: path.symlink_to("/etc/passwd"), os.mkfifo])
def test_an_order_that_is_no_plain_file(bench: Bench, make: Callable[[Path], object]) -> None:
    make(bench.order)
    bench.confirm()
    found = su.run(bench.place)
    assert (found["state"], found["reason"]) == ("failed", "order_unreadable")


def test_an_unreadable_order_is_said_again_at_every_run(bench: Bench) -> None:
    """The runner tells by the time of the result that it is about the order that lies there now."""
    bench.order.mkdir()
    bench.confirm()
    su.run(bench.place)
    os.utime(bench.place.result, (1, 1))
    su.run(bench.place)
    assert bench.place.result.stat().st_mtime > 1


def test_an_order_below_a_linked_directory_is_not_read(bench: Bench) -> None:
    """The runner account may not let root read for it: neither through a directory it links nor a file of others."""
    elsewhere = bench.runner / "elsewhere"
    bench.order.parent.rename(elsewhere)
    bench.order.parent.symlink_to(elsewhere)
    found = bench.run(bench.ask())
    assert (found["reason"], found["order"]) == ("order_unreadable", hashlib.sha256(b"").hexdigest())
    assert bench.calls() == []


def test_an_order_another_account_wrote_is_not_read(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    read = su.read_open
    monkeypatch.setattr(su, "read_open", lambda handle, owner, shared: read(handle, owner + (shared == 0), shared))
    found = bench.run(bench.ask())
    assert (found["reason"], found["order"]) == ("order_unreadable", hashlib.sha256(b"").hexdigest())


def test_a_service_that_is_not_ready_says_so_once_that_lasted(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fault that passes is not said, because a report of it ends the update at the hub."""
    monkeypatch.setattr(su, "Place", lambda: bench.place)
    assert su.main() == 0
    for _ in range(2):
        bench.place.config.chmod(0o666)
        assert su.main() == 1
        bench.now += timedelta(seconds=su.READY - 1)
        assert su.main() == 1
        assert not bench.place.not_ready.exists()
        bench.place.config.chmod(0o644)
        assert su.main() == 0  # it counts anew the next time
        assert not bench.place.failing.exists()
    bench.place.config.chmod(0o666)
    for _ in range(2):
        assert su.main() == 1
        bench.now += timedelta(seconds=su.READY)
    assert bench.place.not_ready.read_bytes() == b""


def test_a_service_that_is_ready_again_says_so_before_it_works(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its checks and the update take long: the runner must not report it as not ready meanwhile. A run that then cannot
    write its files has failed since the first one that did."""
    monkeypatch.setattr(su, "Place", lambda: bench.place)
    bench.place.not_ready.touch()
    marks: list[bool] = []

    def slow(*_args: Any) -> Any:
        marks.append(bench.place.not_ready.exists())
        raise su.Passing("fetch_failed")

    monkeypatch.setattr(su, "check", slow)
    monkeypatch.setattr(su, "postponed", functools.partial(_raise, OSError("no space")))
    bench.order.write_text(json.dumps(bench.ask()), encoding="utf-8")
    for expected in (False, True):
        bench.confirm()
        assert su.main() == 1
        assert bench.place.not_ready.exists() is expected
        bench.now += timedelta(seconds=su.READY)
    assert marks == [False, False]


@pytest.mark.parametrize("name", ["config", "result"])
def test_a_trusted_file_others_can_write_stops_the_service(bench: Bench, name: str) -> None:
    path = getattr(bench.place, name)
    if name == "result":
        path.write_text("{}", encoding="utf-8")
    path.chmod(0o666)
    with pytest.raises(OSError, match="trusted"):
        bench.run(bench.ask())
    assert bench.calls() == []


def test_a_foreign_owner_of_the_configuration_stops_the_service(bench: Bench) -> None:
    bench.place.owner += 1
    with pytest.raises(OSError, match="trusted"):
        bench.run(bench.ask())


# ------------------------------------------------------------------------------------------------- the update itself


def test_a_failed_update_names_its_reason_and_what_the_exit_code_says(bench: Bench) -> None:
    line = "release.red commit=x phase=switch reason=daemon_ready exit=2"
    merge = bench.commit("red", bench.base, bench.head, code=2, line=line)
    found = bench.run(bench.ask(merge))
    assert (found["state"], found["reason"], found["exit"], found["floor"]) == ("failed", "daemon_ready", 2, merge)
    assert su.run(bench.place) is None
    assert len(bench.calls()) == 1


def test_an_update_that_hangs_ends_and_the_service_takes_the_next_order(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = "import time\ntime.sleep(60)\n"
    monkeypatch.setattr(su, "INSTALL_S", 0.5)
    with monkeypatch.context() as patched:
        write = su.write_file
        patched.setattr(
            su,
            "write_file",
            lambda path, content, mode: write(path, script.encode() if path == bench.place.script else content, mode),
        )
        found = bench.run(bench.ask())
    assert (found["state"], found["reason"], found["exit"]) == ("failed", "update_timeout", None)
    monkeypatch.setattr(su, "INSTALL_S", 60)
    newer = bench.commit("newer", bench.merge, bench.commit("next", bench.head))
    assert bench.run(bench.ask(newer))["state"] == "done"


LAUNCHCTL = """#!/bin/sh
echo "$*" >> '{log}'
[ "$1" = print ] && exit {code}
exit 0
"""


@pytest.mark.parametrize(
    "case",
    [
        (113, None, None, True),
        (0, None, None, False),
        (124, None, None, True),  # launchd refuses to start a loaded one
        (113, "a file", None, False),
        (113, "unreadable", None, False),
        (113, None, 3, True),  # the update itself could not start the old runner again
        (113, "a file", 3, False),
        (113, None, -9, True),  # a signal ended the update between the stop and the start
        (113, "a file", -9, False),
        (113, None, 1, None),  # a refused update stopped nothing, and a release command may be at work
    ],
)
def test_an_update_that_was_ended_leaves_no_stopped_runner(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: tuple[int, str | None, int | None, bool | None]
) -> None:
    """Except while a switch is unfinished: its store may be half moved, so a person looks first. It looks again,
    because launchd may end a daemon it was told to stop only later."""
    loaded, pending, code, started = case
    log, program = tmp_path / "launchctl.log", tmp_path / "launchctl"
    program.write_text(LAUNCHCTL.format(log=log, code=loaded), encoding="utf-8")
    program.chmod(0o755)
    bench.place.launchctl = str(program)
    if pending == "a file":
        (bench.runner / su.SWITCH_PENDING).touch()
    elif pending == "unreadable":
        lstat = Path.lstat

        def broken(path: Path) -> os.stat_result:
            if path.name == su.SWITCH_PENDING:
                raise PermissionError
            return lstat(path)

        monkeypatch.setattr(Path, "lstat", broken)
    ended = None if code is None else subprocess.CompletedProcess([], code, b"", b"")
    monkeypatch.setattr(su, "bounded", lambda *args: ended if args[3] == su.INSTALL_S else BOUNDED(*args))
    found = bench.run(bench.ask())
    assert (found["state"], found["exit"]) == ("failed", None if code is None else code & 0xFF)
    assert found["reason"] == ("update_timeout" if code is None else "update_failed")
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    asked = [] if pending or started is None else ["print system/swiss.dfx.agent-runner"]
    start = ["bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-runner.plist"]
    assert calls == [*asked, *(start if started else [])] * su.START_TRIES


BOUNDED = su.bounded


@pytest.mark.parametrize("ends", [False, True])
def test_no_runner_is_started_while_a_release_command_runs(bench: Bench, tmp_path: Path, ends: bool) -> None:
    """The release command stopped it to copy the store and has not marked its switch yet; once it ended, the service
    looks again, with the lock of its own, also in a later run when it held the lock for all the looks of this one."""
    log, program = tmp_path / "launchctl.log", tmp_path / "launchctl"
    program.write_text(LAUNCHCTL.format(log=log, code=113), encoding="utf-8")
    program.chmod(0o755)
    bench.place.launchctl = str(program)
    held = os.open(bench.place.lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if ends and len(pauses) == 1:
            fcntl.flock(held, fcntl.LOCK_UN)

    bench.place.sleep = pause
    bench.place.owed.touch()
    assert su.run(bench.place) is None  # there is no order, only what an update before it left
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert (len(calls), bench.place.owed.exists()) == ((4, False) if ends else (0, True))
    os.close(held)
    su.run(bench.place)
    assert (len(log.read_text(encoding="utf-8").splitlines()), bench.place.owed.exists()) == (4 if ends else 6, False)
    with su.release_lock(bench.place) as ours, su.release_lock(bench.place) as again:
        assert (ours, again) == (True, False)
    bench.place.lock = tmp_path  # a directory: nobody can tell, so nothing is started
    with su.release_lock(bench.place) as ours:
        assert not ours


@pytest.mark.parametrize("silent", ["launchctl", "the mark of a switch"])
def test_a_look_without_an_answer_settles_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, silent: str
) -> None:
    program = tmp_path / "launchctl"
    program.write_text("#!/bin/sh\nexit 5\n" if silent == "launchctl" else "#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    bench.place.launchctl = str(program)
    lstat = Path.lstat

    def broken(path: Path) -> os.stat_result:
        if path.name == su.SWITCH_PENDING:
            raise PermissionError
        return lstat(path)

    bench.place.owed.touch()
    with monkeypatch.context() as patched:
        if silent != "launchctl":
            patched.setattr(Path, "lstat", broken)
        su.run(bench.place)
    assert bench.place.owed.exists()
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    su.run(bench.place)
    assert not bench.place.owed.exists()


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("code", [0, 1, None])
def test_the_look_at_the_runner_is_owed_from_before_the_update_on(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, before: bool, code: int | None
) -> None:
    """A service that ends with its update (None) looks in its next run; a refused update settles no older debt."""

    def update_ends(*args: Any) -> Any:
        if args[3] != su.INSTALL_S:
            return BOUNDED(*args)
        assert bench.place.owed.exists()
        if code is None:
            raise KeyboardInterrupt
        return subprocess.CompletedProcess([], code, b"", b"")

    monkeypatch.setattr(su, "bounded", update_ends)
    place, config = bench.place, su.load_config(bench.place)
    content = json.dumps(bench.ask()).encode()
    bench.order.write_bytes(content)
    bench.confirm()
    if before:
        place.owed.touch()
    started = {"order": hashlib.sha256(content).hexdigest(), "state": "started"}
    with contextlib.suppress(su.Refused, KeyboardInterrupt):
        su.begin(place, config, su.parse_order(content), {}, started)
    assert place.owed.exists() is (code is None or (before and code == 1))


def test_the_service_and_the_release_command_take_the_same_lock_and_configuration() -> None:
    ru = _load("runner_update", "runner_update_beside_the_service")
    assert (su.LOCK, su.MAX_ORDER) == (ru.LOCK_PATH, ru.MAX_CONFIG)


def test_an_update_ends_after_the_hub_gave_it_up() -> None:
    assert update.END_MAX.total_seconds() < su.INSTALL_S


def test_a_reason_of_two_parts_reaches_the_hub_in_its_form(bench: Bench) -> None:
    line = "release.red commit=x phase=switch reason=way_back_migrated+daemon_did_not_stop exit=3"
    found = bench.run(bench.ask(bench.commit("stuck", bench.base, bench.head, code=3, line=line)))
    assert (found["reason"], found["exit"]) == ("way_back_migrated_daemon_did_not_stop", 3)


def test_a_run_the_service_did_not_survive_ends_interrupted_and_is_not_tried_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dies(*_args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(su, "install", dies)
        with pytest.raises(KeyboardInterrupt):
            bench.run(bench.ask())
    assert json.loads(bench.place.result.read_bytes())["state"] == "started"
    found = su.run(bench.place)
    assert (found["state"], found["reason"]) == ("failed", "interrupted")
    assert su.run(bench.place) is None
    assert bench.calls() == []


def test_a_fault_of_the_service_ends_the_order_by_name(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(su, "check", functools.partial(_raise, RuntimeError("secret")))
    found = bench.run(bench.ask())
    assert (found["state"], found["reason"]) == ("failed", "unexpected_runtimeerror")
    assert "secret" not in bench.place.result.read_text(encoding="utf-8")


def _raise(error: BaseException, *_args: object) -> None:
    raise error


def test_the_hub_has_a_sentence_for_every_reason_of_the_service() -> None:
    source = (ROOT / "scripts" / "release" / "self_update.py").read_text(encoding="utf-8")
    table = source.split("| Reason |", 1)[1].split("\n\n", 1)[0]
    reasons = {cell for row in table.splitlines()[2:] for cell in row.split("|")[1].replace("`", "").split(", ")}
    named = {reason.strip() for reason in reasons} | {"interrupted"}
    assert named | {"not_started", "not_ended", "service_missing", "service_not_ready"} == set(update.SENTENCES)


def test_the_release_text_reads_as_at_the_hub(bench: Bench) -> None:
    release = bench.text()
    ours, theirs = su.parse_release(release), text.parse(release)
    for field in dataclasses.fields(ours):
        assert getattr(ours, field.name) == getattr(theirs, field.name)
