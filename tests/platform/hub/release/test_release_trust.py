"""U-HUB-release (ADR-1821, owner's correction of 2026-12-19): only keys the receiving device itself allowlists, for
exactly the one production target an operator bound in the trusted configuration of the hub's host, count - when the
approval arrives and again right before the executor's write. A registered key that is not allowlisted, another
target (also with its own device key, in this or another workgroup), a changed device key, a key withdrawn after 2/2,
and a missing, unsafe, empty or unparsable configuration never count.

The files are made with the test process's own user as their owner (`owner=os.getuid()`); on the hub the owner is
root (`trust.OWNER_UID`)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub import config
from agent_hub.config import ConfigError, load_config
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.deploy import sshsig
from agent_hub.merging import executor
from agent_hub.release import gate, jobs, trust
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import VERSION, Engine, Writer, grant
from tests.platform.hub.release.support import (
    HEAD,
    Authenticator,
    Device,
    allowed_signers_line,
    approve,
    configure_mailbox,
    enroll,
    fingerprint_of,
    github_facts,
    release_text,
    scene_release,
    withdraw,
)
from tests.platform.hub.workitems.support import second_wg

pytestmark = pytest.mark.usefixtures("two_keys")

RP = "agent.dfx.swiss"
ORIGIN = "https://agent.dfx.swiss"
ME = os.getuid()


def _write(directory: Path, *, signers: str, device: str, target: str, mode: int = 0o644) -> Path:
    directory.mkdir(mode=0o755, exist_ok=True)
    os.chmod(directory, 0o755)
    for name, text in ((trust.ALLOWED_SIGNERS, signers), (trust.DEVICE_KEY, device), (trust.TARGET, target)):
        path = directory / name
        path.write_text(text, encoding="ascii")
        os.chmod(path, mode)
    return directory


def _config(tmp_path: Path, keys: list[Authenticator], **changes: str) -> tuple[Path, UUID, bytes]:
    target_id, raw = UUID(uuid7()), ed25519_public_raw(Ed25519PrivateKey.generate())
    target = str(target_id)
    signers = "".join(allowed_signers_line(key) + "\n" for key in keys)
    values = {"signers": signers, "device": sshsig.ed25519_key_line(raw) + " device\n", "target": target + "\n"}
    values.update(changes)
    written = _write(tmp_path / "trust", signers=values["signers"], device=values["device"], target=values["target"])
    return written, target_id, raw


def test_a_safe_configuration_loads_only_the_counting_lines(tmp_path: Path) -> None:
    one, two = Authenticator(RP, ORIGIN), Authenticator(RP, ORIGIN)
    other_rp, other_ns, ca = Authenticator("evil.example", ORIGIN), Authenticator(RP, ORIGIN), Authenticator(RP, ORIGIN)
    signers = "\n".join(
        [
            "# the gate's allowed_signers of agent-core/agent-hub",
            "",
            allowed_signers_line(one),
            f'ops namespaces="git,dfx-deploy-prd" {sshsig.sk_key_line(two.point, RP)} a comment',
            allowed_signers_line(other_rp),  # another application: never counts
            allowed_signers_line(other_ns, namespaces="dfx-deploy-stg"),  # another namespace
            f"ops {sshsig.sk_key_line(other_ns.point, RP)}",  # no namespaces: never counts here
            f'ops cert-authority,namespaces="dfx-deploy-prd" {sshsig.sk_key_line(ca.point, RP)}',
            "ops " + sshsig.ed25519_key_line(bytes(range(32))),  # the device's own kind of key
        ]
    )
    directory, target, raw = _config(tmp_path, [], signers=signers + "\n")
    found = trust.load(directory, RP, owner=ME)
    assert (found.target, found.device_key) == (target, raw)
    assert found.fingerprints == {fingerprint_of(one), fingerprint_of(two)}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("missing_dir", "missing"),
        ("missing_file", "missing"),
        ("group_writable", "unsafe"),
        ("other_writable", "unsafe"),
        ("dir_writable", "unsafe"),
        ("foreign_owner", "unsafe"),
        ("symlink", "unsafe"),
        ("empty", "empty"),
        ("unparsable", "invalid"),
        ("bad_target", "invalid"),
        ("bad_device", "invalid"),
        ("two_devices", "invalid"),
        ("not_configured", "not_configured"),
    ],
)
def test_every_unsafe_or_broken_configuration_is_untrusted(tmp_path: Path, change: str, code: str) -> None:
    key = Authenticator(RP, ORIGIN)
    directory, _target, raw = _config(tmp_path, [key])
    line = sshsig.ed25519_key_line(raw)
    owner, path = _broken(tmp_path, directory, key, line, change)
    with pytest.raises(trust.Untrusted) as refused:
        trust.load(path, RP, owner=owner)
    assert refused.value.code == code
    trust.install(trust.Trust(UUID(uuid7()), raw, frozenset({"x"})))
    assert trust.reload(path, RP, owner=owner) == code
    assert (trust.current(), trust.problem()) == (None, code)  # a failed reload withdraws the trust held before


def _broken(tmp_path: Path, directory: Path, key: Authenticator, line: str, change: str) -> tuple[int, Path | None]:
    """The owner and directory of a configuration broken by `change` (`test_every_unsafe_...`)."""
    signers, device, target = (directory / name for name in (trust.ALLOWED_SIGNERS, trust.DEVICE_KEY, trust.TARGET))

    def symlink() -> None:
        real = tmp_path / "elsewhere"
        target.rename(real)
        target.symlink_to(real)

    edits: dict[str, Any] = {
        "missing_file": target.unlink,
        "group_writable": lambda: os.chmod(signers, 0o664),
        "other_writable": lambda: os.chmod(device, 0o646),
        "dir_writable": lambda: os.chmod(directory, 0o775),
        "symlink": symlink,
        "empty": lambda: signers.write_text("# nobody yet\n\n", encoding="ascii"),
        "unparsable": lambda: signers.write_text(allowed_signers_line(key) + "\nops broken\n", encoding="ascii"),
        "bad_target": lambda: target.write_text("agent-core/agent-hub\n", encoding="ascii"),
        "bad_device": lambda: device.write_text("ssh-ed25519 AAAA\n", encoding="ascii"),
        "two_devices": lambda: device.write_text(f"{line}\n{line}\n", encoding="ascii"),
    }
    if change in edits:
        edits[change]()
    owner = ME + 1 if change == "foreign_owner" else ME
    paths = {"missing_dir": tmp_path / "nowhere", "not_configured": None}
    return owner, paths.get(change, directory)


def _approver(checkpoints: Checkpoints) -> tuple[Any, Device, str]:
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    _mailbox, device = configure_mailbox(checkpoints)
    return writer, device, release_text(checkpoints.outbox.hub.clock())


def test_two_allowlisted_keys_of_one_person_loaded_from_the_files_order_one_merge(
    checkpoints: Checkpoints, tmp_path: Path
) -> None:
    writer, device, release = _approver(checkpoints)
    first = enroll(checkpoints, writer.id, allowlisted=False)
    second = enroll(checkpoints, writer.id, allowlisted=False)
    signers = allowed_signers_line(first) + "\n" + allowed_signers_line(second) + "\n"
    raw = ed25519_public_raw(device.key)
    directory = _write(
        tmp_path / "trust", signers=signers, device=sshsig.ed25519_key_line(raw) + "\n", target=f"{device.target}\n"
    )
    assert trust.reload(directory, checkpoints.outbox.hub.config.public.rp_id, owner=ME) is None
    seq, signed = device.propose(release)
    signatures = (first.approve(release), second.approve(release))
    for key, signature in zip((first, second), signatures, strict=True):
        status, body = approve(
            checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature
        )
        assert status == 200, body
    assert body["state"] == "ordered"
    again = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, signature=signatures[1])
    assert again == (200, body)  # the idempotent retry
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(1,)]


def test_a_registered_key_that_the_device_does_not_allowlist_is_refused(checkpoints: Checkpoints) -> None:
    writer, device, release = _approver(checkpoints)
    key = enroll(checkpoints, writer.id, allowlisted=False)
    status, body = approve(checkpoints, writer, device, key, release)
    assert (status, body) == (403, {"error": "forbidden", "detail": {"reason": "key_not_allowlisted"}})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_another_target_with_its_own_device_key_never_authorizes(checkpoints: Checkpoints) -> None:
    writer, device, release = _approver(checkpoints)
    key = enroll(checkpoints, writer.id)
    # a target a member created through the API, with its own device key, in the same workgroup
    rogue = Device(device.desk, device.wg)
    assert approve(checkpoints, writer, rogue, key, release)[1]["detail"] == {"reason": "target_untrusted"}
    # in another workgroup of the person
    other = UUID(second_wg(checkpoints.outbox.desk, writer))
    elsewhere = Device(device.desk, other)
    status, body = approve(checkpoints, writer, elsewhere, key, release, wg=other)
    assert status in (403, 409), body  # no grant there, or an untrusted target
    # the bound target ID, but the hub's stored device key is not the configured one
    device.rekey(ed25519_public_raw(rogue.key))
    assert approve(checkpoints, writer, device, key, release)[1]["detail"] == {"reason": "target_untrusted"}
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_the_list_names_the_bound_target_and_never_another(checkpoints: Checkpoints) -> None:
    """The one target whose rollout steps a client shows (ADR-1821 section 11): never a newer one a member created, and
    none once the trust is gone, names another target, or the target's key changed or it is retired."""
    _writer, device, _release = _approver(checkpoints)
    url = f"/v1/workgroups/{checkpoints.scene.wg}/release-approvals"

    def named() -> str | None:
        answer = checkpoints.scene.reader.browser.get(url, params={"repo": "DFXswiss/agent", "number": 1830})
        assert answer.status_code == 200, answer.text
        target = answer.json()["target"]
        return None if target is None else str(target)

    bound = trust.current()
    assert bound is not None
    rogue = Device(device.desk, device.wg)
    assert named() == str(device.target)
    trust.install(None, "unsafe")
    assert named() is None
    trust.install(trust.Trust(rogue.target, bound.device_key, bound.fingerprints))  # bound, but with another key
    assert named() is None
    trust.install(bound)
    assert named() == str(device.target)
    raw = ed25519_public_raw(device.key)
    device.rekey(ed25519_public_raw(rogue.key))
    assert named() is None
    device.rekey(raw)
    assert named() == str(device.target)
    device.retire()
    assert named() is None


def test_without_the_trusted_configuration_no_approval_counts(checkpoints: Checkpoints) -> None:
    writer, device, release = _approver(checkpoints)
    key = enroll(checkpoints, writer.id)
    trust.install(None, "unsafe")
    assert approve(checkpoints, writer, device, key, release)[1]["detail"] == {"reason": "trust_unavailable"}


def _ordered(checkpoints: Checkpoints) -> tuple[Device, list[Authenticator]]:
    writer, device, release = _approver(checkpoints)
    keys = [enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)]
    seq, signed = device.propose(release)
    for key in keys:
        assert approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)[0] == 200
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    gate.relying(checkpoints.outbox.hub.config)
    return device, keys


def _run(checkpoints: Checkpoints) -> tuple[Writer, list[tuple[object, ...]]]:
    hub, writer = checkpoints.outbox.hub, Writer()
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=writer)
    return writer, checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("withdraw_one", "release_unapproved"),
        ("withdraw_both", "release_unapproved"),
        ("trust_gone", "release_untrusted"),
        ("device_key_changed", "release_untrusted"),
        ("target_retired", "release_untrusted"),
        ("config_rebound", "release_untrusted"),
    ],
)
def test_a_change_of_the_trust_after_2_of_2_refuses_right_before_the_write(
    checkpoints: Checkpoints, change: str, reason: str
) -> None:
    device, keys = _ordered(checkpoints)
    if change == "withdraw_one":
        withdraw(keys[0])
    elif change == "withdraw_both":
        withdraw(*keys)
    elif change == "trust_gone":
        trust.install(None, "missing")
    elif change == "device_key_changed":
        device.rekey(bytes(range(32)))
    elif change == "target_retired":
        device.retire()
    elif change == "config_rebound":
        found = trust.current()
        assert found is not None
        trust.install(trust.Trust(UUID(uuid7()), found.device_key, found.fingerprints))
    writer, states = _run(checkpoints)
    assert writer.calls == []
    assert states == [("refused", reason)]
    listed = checkpoints.scene.reader.browser.get(
        f"/v1/workgroups/{checkpoints.scene.wg}/release-approvals", params={"repo": "DFXswiss/agent", "number": 1830}
    ).json()["requests"][0]
    assert listed["reason"] == reason  # the refused merge request's reason
    assert listed["count"] <= len(listed["approvals"])


def test_the_unchanged_trust_writes_exactly_the_head(checkpoints: Checkpoints) -> None:
    _ordered(checkpoints)
    github_facts(checkpoints)  # the head is approved at GitHub: the request does not wait (section 7)
    writer, states = _run(checkpoints)
    assert [head for _id, head, _method in writer.calls] == [HEAD]
    assert states == [("merged", None)]


def test_the_setting_is_an_absolute_path_and_the_job_reads_it_into_memory(tmp_path: Path) -> None:
    assert load_config(hub_environ()).release_trust_dir is None
    loaded = load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_DIR=str(tmp_path / "absent")))
    assert loaded.release_trust_dir == tmp_path / "absent"  # not checked at start: each reload is fail-closed
    with pytest.raises(ConfigError, match="AGENT_HUB_RELEASE_TRUST_DIR must be an absolute path"):
        load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_DIR="relative/trust"))
    assert config.RELEASE_TRUST_DIR in config.KNOWN_VARIABLES
    context = SimpleNamespace(config=loaded, clock=lambda: None)
    trust.install(trust.Trust(UUID(uuid7()), bytes(32), frozenset({"x"})))
    assert jobs.reload_trust(context) == 0  # the hub runs as no root owner here, and the directory is absent
    assert (trust.current(), trust.problem()) == (None, "missing")


def _first_then_second(checkpoints: Checkpoints) -> tuple[Any, Device, str, int, str, list[Authenticator]]:
    writer, device, release = _approver(checkpoints)
    keys = [enroll(checkpoints, writer.id), enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)]
    seq, signed = device.propose(release)
    status, body = approve(checkpoints, writer, device, keys[0], release, seq=seq, proposal_sig=signed)
    assert (status, body["count"], body["state"]) == (200, 1, "open")
    return writer, device, release, seq, signed, keys


def _merge_count(checkpoints: Checkpoints) -> int:
    return int(checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request")[0][0])


@pytest.mark.parametrize("change", ["withdrawn", "retired"])
def test_a_first_approval_that_stopped_counting_orders_nothing_and_another_key_still_can(
    checkpoints: Checkpoints, change: str
) -> None:
    """Review 1 of c7c21008: the second approval counts again every stored approval - a first key withdrawn from the
    allowlist, or its approval passkey retired, between the two approvals no longer counts: the second approval is
    stored, nothing is ordered and the request stays open (1/2); its retry answers that state; a further allowlisted
    key then orders exactly one merge."""
    writer, device, release, seq, signed, keys = _first_then_second(checkpoints)
    if change == "withdrawn":
        withdraw(keys[0])
    else:
        checkpoints.outbox.desk.execute(
            "UPDATE hub.approval_passkey SET retired_at = now() WHERE credential_id = %s", keys[0].credential
        )
    signature = keys[1].approve(release)
    status, body = approve(
        checkpoints, writer, device, keys[1], release, seq=seq, proposal_sig=signed, signature=signature
    )
    assert (status, body["state"], body["count"], body["merge_request"]) == (200, "open", 1, None)
    assert len(body["approvals"]) == 2  # both stored (E-66), one counts
    assert body["reason"] == ("key_not_allowlisted" if change == "withdrawn" else "key_retired")
    assert _merge_count(checkpoints) == 0
    retried = approve(checkpoints, writer, device, keys[1], release, seq=seq, proposal_sig=signed, signature=signature)
    assert retried == (200, body)  # the retry: the stored state, nothing ordered
    assert _merge_count(checkpoints) == 0
    status, ordered = approve(checkpoints, writer, device, keys[2], release, seq=seq, proposal_sig=signed)
    assert (status, ordered["state"], ordered["count"]) == (200, "ordered", 2)
    assert _merge_count(checkpoints) == 1
    assert ordered["reason"] == ("key_not_allowlisted" if change == "withdrawn" else "key_retired")  # still shown


def test_the_fixture_lets_a_test_hub_read_its_own_temporary_configuration(tmp_path: Path) -> None:
    """`AGENT_HUB_RELEASE_TRUST_FIXTURE=1` (the browser regression's hub): the files of a temporary directory the test
    wrote, owned by the hub process's own user, hold; without it the same files are foreign (`unsafe`) and nothing
    counts; without `AGENT_HUB_RELEASE_TRUST_DIR` no default path is read (`not_configured`)."""
    rp_id = load_config(hub_environ()).public.rp_id  # the allowlist counts keys of the hub's own RP ID
    key = Authenticator(rp_id, ORIGIN)
    directory, target, _raw = _config(tmp_path, [key])
    plain = load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_DIR=str(directory)))
    assert plain.release_trust_owner == trust.OWNER_UID
    fixture = load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_DIR=str(directory), AGENT_HUB_RELEASE_TRUST_FIXTURE="1"))
    assert fixture.release_trust_owner == os.geteuid()
    if os.geteuid() != trust.OWNER_UID:  # as root the root-owned check holds anyway
        assert jobs.reload_trust(SimpleNamespace(config=plain, clock=lambda: None)) == 0
        assert trust.problem() == "unsafe"
    assert jobs.reload_trust(SimpleNamespace(config=fixture, clock=lambda: None)) == 1
    found = trust.current()
    assert found is not None
    assert (found.target, found.fingerprints) == (target, frozenset({fingerprint_of(key)}))
    unset = load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_FIXTURE="1"))
    assert jobs.reload_trust(SimpleNamespace(config=unset, clock=lambda: None)) == 0
    assert (trust.current(), trust.problem()) == (None, "not_configured")
    assert config.RELEASE_TRUST_FIXTURE in config.KNOWN_VARIABLES


def test_the_production_hub_refuses_the_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_production", lambda _origin: True)
    with pytest.raises(ConfigError, match="AGENT_HUB_RELEASE_TRUST_FIXTURE is refused on the production hub"):
        config._release_trust_owner({"AGENT_HUB_RELEASE_TRUST_FIXTURE": "1"}, production=config._production("x"))
    with pytest.raises(ConfigError, match="AGENT_HUB_RELEASE_TRUST_FIXTURE must be 1 or unset"):
        load_config(hub_environ(AGENT_HUB_RELEASE_TRUST_FIXTURE="yes"))
    assert config._release_trust_owner({}, production=True) == trust.OWNER_UID
