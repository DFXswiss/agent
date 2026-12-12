"""U-RUN-vault-ssh (ADR-101 decision 2, ADR-904 decision 9, stage S1d): SSH keys of the vault answered as an SSH agent
on the device (`agent_runner.vaultuse.ssh`).

- each key is asked from the hub with the tool `ssh` and opened on the device; its refusals reach the session with the
  reason and the owner's remedy, also the missing confirmation (`confirm`); a key that is encrypted or of another type,
  and host entries that are no known_hosts lines, are refused before anything is forwarded;
- the agent lists the keys and signs with them (Ed25519, ECDSA, RSA with SHA-2 only) - every signature verifies with
  the public key - and refuses everything else (adding, removing, locking, other extensions);
- a key with the owner's hosts signs only in a connection bound (`session-bind@openssh.com`, its signature verified) to
  those host keys at every hop, for an authentication request of exactly the bound session.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/vault/items/{id}/use`), verified org logs
and a real store; keys and host keys are made by `cryptography` for each run."""

from __future__ import annotations

import asyncio
import base64
import struct
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, x25519
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import item, ssh
from tests.platform.runner.credentials.kit import Env, kit_env, pid

from .kit import record, serve_use, store_key, world_with_agent
from .kit import use_answer as plain_answer


def use_answer(found: dict[str, Any], **override: Any) -> dict[str, Any]:
    """The hub's answer for the tool `ssh`: the item and how long the decision holds (`valid_seconds`)."""
    return plain_answer(found, **{"valid_seconds": 5, **override})


SESSION = pid("session/one")
FIRST, SECOND = pid("vault/item/one"), pid("vault/item/two")
OPENSSH = serialization.PrivateFormat.OpenSSH
PKCS8 = serialization.PrivateFormat.PKCS8
NONE = serialization.NoEncryption()


def run(dsn: str, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, world_with_agent()) as env:
            await store_key(env, "wg")
            await body(env)

    asyncio.run(main())


def text(private: Any, form: serialization.PrivateFormat = OPENSSH, encryption: Any = NONE) -> str:
    encoding = serialization.Encoding.PEM
    return str(private.private_bytes(encoding, form, encryption).decode())


def public_line(private: Any) -> str:
    raw = private.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    return str(raw.decode())


def blob_of(private: Any) -> bytes:
    return base64.b64decode(public_line(private).split()[1])


def ssh_body(private: Any, hosts: str | None = None) -> dict[str, Any]:
    fields: dict[str, Any] = {"private_key": text(private), "user": "deploy"}
    if hosts is not None:
        fields["hosts"] = hosts
    return {"name": "Deploy key", "fields": fields}


def key(private: Any, hosts: str | None = None) -> ssh.Key:
    found, count = ssh.host_keys(hosts)
    return ssh.Key(FIRST, "wg", blob_of(private), found, count, private)


def message(kind: int, *parts: bytes) -> bytes:
    return bytes([kind]) + b"".join(parts)


def sign_request(blob: bytes, data: bytes, flags: int = 0) -> bytes:
    return message(ssh.SIGN_REQUEST, ssh.string(blob), ssh.string(data), struct.pack(">I", flags))


def userauth(session: bytes) -> bytes:
    return ssh.string(session) + bytes([ssh.USERAUTH_REQUEST]) + ssh.string(b"deploy")


def host_sign(host: Any, data: bytes) -> bytes:
    """The SSH signature blob of `data` by a host key, as an SSH server makes it."""
    if isinstance(host, ed25519.Ed25519PrivateKey):
        return ssh.string(b"ssh-ed25519") + ssh.string(host.sign(data))
    if isinstance(host, ec.EllipticCurvePrivateKey):
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature  # noqa: PLC0415

        r, s = decode_dss_signature(host.sign(data, ec.ECDSA(hashes.SHA256())))
        return ssh.string(b"ecdsa-sha2-nistp256") + ssh.string(ssh.mpint(r) + ssh.mpint(s))
    return ssh.string(b"rsa-sha2-512") + ssh.string(host.sign(data, padding.PKCS1v15(), hashes.SHA512()))


def bind(host: Any, session: bytes, *, forwarding: bool = False, signature: bytes | None = None) -> bytes:
    sig = host_sign(host, session) if signature is None else signature
    return message(
        ssh.EXTENSION,
        ssh.string(ssh.SESSION_BIND),
        ssh.string(blob_of(host)),
        ssh.string(session),
        ssh.string(sig),
        bytes([1 if forwarding else 0]),
    )


def signature_of(answer: bytes) -> tuple[bytes, bytes]:
    assert answer[0] == ssh.SIGN_RESPONSE
    reader = ssh.Reader(ssh.Reader(answer[1:]).string())
    return reader.string(), reader.string()


# -- opening the keys --------------------------------------------------------------------------------------------


def test_each_key_is_asked_with_the_tool_ssh_and_opened_on_the_device(store_dsn: str) -> None:
    edwards, rsa_key = (
        ed25519.Ed25519PrivateKey.generate(),
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
    )
    host = ed25519.Ed25519PrivateKey.generate()

    async def run_it(env: Env) -> None:
        hosts = f"# the owner's hosts\n\nbuild.example.com,*.example.org {public_line(host)}\n"
        first = record(ssh_body(edwards, hosts), kind="ssh_key", item_id=FIRST)
        second = record(
            {"name": "PEM", "fields": {"private_key": text(rsa_key, PKCS8)}}, kind="ssh_key", item_id=SECOND
        )
        seen = serve_use(env.hub, [(200, use_answer(first)), (200, use_answer(second))])
        keys = await ssh.open_keys(env.context, SESSION, [FIRST, SECOND])
        assert seen == [
            (FIRST, {"session_id": SESSION, "tool": "ssh"}),
            (SECOND, {"session_id": SESSION, "tool": "ssh"}),
        ]
        assert [(k.item_id, k.scope, k.host_count) for k in keys] == [(FIRST, "wg", 1), (SECOND, "wg", 0)]
        assert keys[0].blob == blob_of(edwards)
        assert keys[0].hosts == frozenset({blob_of(host)})
        assert keys[1].blob == blob_of(rsa_key)
        assert "PRIVATE" not in repr(keys[0])
        assert text(edwards) not in env.log()
        # the hub decides again at each connection: allowed, then refused
        serve_use(env.hub, [(200, use_answer(first)), (403, {"error": "forbidden", "detail": {"reason": "confirm"}})])
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=False) is None
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=False) == "rights_denied"
        # the owner switched the release to a confirmation per session during the job (Review 1 pass 2 of #921): the
        # answer keeps the key to a VM of the session alone - refused in another VM, served in the session's own
        only = use_answer(first, session_vm_only=True)
        serve_use(env.hub, [(200, only), (200, only), (200, use_answer(first, session_vm_only=False, valid_seconds=7))])
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=False) == ssh.SESSION_VM_CODE
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=True) is None
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=False) is None
        assert keys[0].valid_seconds == 7  # the validity of the newest decision is kept
        # an answer without its validity (Review 2 of #921): the device cannot tell how long it holds - refused
        serve_use(env.hub, [(200, plain_answer(first))])
        assert await ssh.still_allowed(env.context, SESSION, keys[0], own_vm=True) == ssh.DECISION_MISSING_CODE
        assert ssh.valid_seconds({"valid_seconds": 0}) is None  # the contract allows 1 to 60
        assert ssh.valid_seconds({"valid_seconds": True}) is None

    run(store_dsn, run_it)


@pytest.mark.parametrize(("reason", "message"), [*ssh.WORDS.reasons.items(), (None, ssh.WORDS.central)])
def test_the_hubs_refusal_names_its_reason_and_the_remedy(store_dsn: str, reason: str | None, message: str) -> None:
    async def run_it(env: Env) -> None:
        detail = {} if reason is None else {"reason": reason}
        serve_use(env.hub, [(403, {"error": "forbidden", **({"detail": detail} if detail else {})})])
        with pytest.raises(CheckFailed) as refused:
            await ssh.open_keys(env.context, SESSION, [FIRST])
        assert (refused.value.code, refused.value.message) == ("rights_denied", message)
        assert message.isascii()

    run(store_dsn, run_it)


def test_a_refusal_after_an_opened_key_drops_that_key(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    opened: list[ssh.Key] = []
    original = ssh.key_of

    def keep(found: item.Opened) -> ssh.Key:
        opened.append(original(found))
        return opened[-1]

    monkeypatch.setattr(ssh, "key_of", keep)

    async def run_it(env: Env) -> None:
        first = record(ssh_body(edwards), kind="ssh_key", item_id=FIRST)
        serve_use(env.hub, [(200, use_answer(first)), (403, {"error": "forbidden", "detail": {"reason": "vm"}})])
        with pytest.raises(CheckFailed) as refused:
            await ssh.open_keys(env.context, SESSION, [FIRST, SECOND])
        assert refused.value.message == ssh.WORDS.reasons["vm"]
        assert [k.private for k in opened] == [None]

    run(store_dsn, run_it)


def test_a_hub_out_of_reach_leaves_its_retry_after_with_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #921: the re-check keeps the hub's `Retry-After` of a `429` or `5xx` with the key (the forwarding holds
    for it); an answer of the hub clears it."""
    found = key(ed25519.Ed25519PrivateKey.generate())
    answers: list[Any] = [item.Unreachable(9), item.Unreachable(), {"valid_seconds": 5}]

    async def ask(*_args: Any) -> dict[str, Any]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    monkeypatch.setattr(item, "ask", ask)

    async def body() -> list[tuple[str | None, int | None]]:
        seen = []
        for _ in range(3):
            code = await ssh.still_allowed("ctx", SESSION, found, own_vm=True)
            seen.append((code, found.retry_after))
        return seen

    assert asyncio.run(body()) == [("hub_unreachable", 9), ("hub_unreachable", None), (None, None)]


def test_an_answer_without_its_validity_opens_no_key(store_dsn: str) -> None:
    """Review 2 of #921: the hub's answer for the tool `ssh` says how long its decision holds (`valid_seconds`); without
    it the device forwards nothing and says so (`decision_missing`), also for a key opened before in the same job."""
    edwards = ed25519.Ed25519PrivateKey.generate()
    opened: list[ssh.Key] = []

    async def run_it(env: Env) -> None:
        first = record(ssh_body(edwards), kind="ssh_key", item_id=FIRST)
        second = record(ssh_body(edwards), kind="ssh_key", item_id=SECOND)
        serve_use(env.hub, [(200, use_answer(first)), (200, plain_answer(second))])
        with pytest.raises(CheckFailed) as missing:
            await ssh.open_keys(env.context, SESSION, [FIRST, SECOND])
        assert (missing.value.code, missing.value.message) == (ssh.DECISION_MISSING_CODE, ssh.DECISION_MISSING)
        serve_use(env.hub, [(200, use_answer(first, valid_seconds=9))])
        opened.extend(await ssh.open_keys(env.context, SESSION, [FIRST]))

    run(store_dsn, run_it)
    assert opened[0].valid_seconds == 9


def test_another_kind_is_refused_before_anything_opens(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        found = record({"name": "x", "fields": {"key": "k"}}, item_id=FIRST)
        serve_use(env.hub, [(200, use_answer(found))])
        with pytest.raises(CheckFailed) as refused:
            await ssh.open_keys(env.context, SESSION, [FIRST])
        assert (refused.value.code, refused.value.message) == ("params_invalid", ssh.WORDS.kind.format(kind="api_key"))

    run(store_dsn, run_it)


def test_the_confirmation_and_the_central_executor_name_their_remedy() -> None:
    assert "agent-platform vault confirm" in ssh.WORDS.reasons["confirm"]
    assert "agent-platform vault vm" in ssh.WORDS.reasons["vm"]
    assert "no SSH key was forwarded" in ssh.WORDS.central
    assert "scope session" in ssh.SESSION_VM


def test_an_encrypted_key_or_another_type_is_refused() -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    for good in (
        text(edwards),
        text(ec.generate_private_key(ec.SECP384R1()), PKCS8),
        text(rsa.generate_private_key(public_exponent=65537, key_size=2048), serialization.PrivateFormat.PKCS8),
    ):
        assert ssh.private_key(good) is not None
    encrypted = text(edwards, PKCS8, serialization.BestAvailableEncryption(b"secret"))
    for bad in (
        encrypted,
        text(x25519.X25519PrivateKey.generate(), PKCS8),
        text(ec.generate_private_key(ec.SECP224R1()), PKCS8),
        "not a key",
        "OPENSSH PRIVATE KEY in name only, no key in it",  # the OpenSSH branch with text that does not load
    ):
        with pytest.raises(CheckFailed) as refused:
            ssh.private_key(bad)
        assert (refused.value.code, refused.value.message) == ("params_invalid", ssh.KEY_UNUSABLE)


def test_host_entries_are_known_hosts_lines() -> None:
    host = public_line(ed25519.Ed25519PrivateKey.generate())
    assert ssh.host_keys(None) == (frozenset(), 0)
    assert ssh.host_keys(f"# comment\n\n*.example.com {host} trailing comment\n")[1] == 1
    kind, b64 = host.split()
    for bad in (
        "only-two words",
        f"@cert-authority *.example.com {host}",
        f"host.example.com {kind} !!notbase64!!",
        f"host.example.com ssh-rsa {b64}",  # the type does not match the key
        f"host.example.com {kind} {base64.b64encode(b'xx').decode()}",  # too short for its type field
        "\n".join(f"h{n}.example.com {host}" for n in range(ssh.MAX_HOSTS + 1)),
    ):
        with pytest.raises(CheckFailed) as refused:
            ssh.host_keys(bad)
        assert (refused.value.code, refused.value.message) == ("params_invalid", ssh.HOSTS_UNUSABLE)


@pytest.mark.parametrize(
    "hosts",
    ["# only a comment\n# and another", "\n \n\t\n", "# a comment\n\n  # an indented one\n   \n"],
    ids=["comments-only", "blank-only", "mixed"],
)
def test_a_hosts_field_that_names_no_host_fails_closed(hosts: str) -> None:
    """Review 2 of #921: only an item without `hosts` signs for any host; a field that names no host is refused with
    its reason, never read as an empty set (which `Agent._permitted` takes as any host)."""
    with pytest.raises(CheckFailed) as refused:
        ssh.host_keys(hosts)
    assert (refused.value.code, refused.value.message) == ("params_invalid", ssh.HOSTS_EMPTY)
    private = ed25519.Ed25519PrivateKey.generate()
    opened = item.Opened(FIRST, "wg", "ssh_key", {"private_key": text(private), "hosts": hosts})
    with pytest.raises(CheckFailed) as at_use:
        ssh.key_of(opened)
    assert at_use.value.message == ssh.HOSTS_EMPTY


def test_forget_drops_the_private_key() -> None:
    found = key(ed25519.Ed25519PrivateKey.generate())
    found.forget()
    assert found.private is None
    assert ssh.Agent([found]).answer(message(ssh.REQUEST_IDENTITIES)) == bytes([ssh.IDENTITIES_ANSWER]) + bytes(4)


# -- the agent ---------------------------------------------------------------------------------------------------


def test_the_agent_lists_its_keys_and_signs_with_each_type() -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    curves = [ec.generate_private_key(curve) for curve in (ec.SECP256R1(), ec.SECP384R1(), ec.SECP521R1())]
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    keys = [key(edwards), *(key(each) for each in curves), key(rsa_key)]
    agent = ssh.Agent(keys)
    listed = ssh.Reader(agent.answer(message(ssh.REQUEST_IDENTITIES)))
    assert listed.byte() == ssh.IDENTITIES_ANSWER
    assert listed.uint32() == len(keys)
    assert [(listed.string(), listed.string()) for _ in keys] == [(k.blob, f"vault:{FIRST}".encode()) for k in keys]
    data = b"data to sign"
    algorithm, raw = signature_of(agent.answer(sign_request(keys[0].blob, data)))
    assert algorithm == b"ssh-ed25519"
    edwards.public_key().verify(raw, data)
    for private, (name, digest) in zip(
        curves, (("nistp256", hashes.SHA256), ("nistp384", hashes.SHA384), ("nistp521", hashes.SHA512)), strict=True
    ):
        algorithm, raw = signature_of(agent.answer(sign_request(blob_of(private), data)))
        assert algorithm == f"ecdsa-sha2-{name}".encode()
        values = ssh.Reader(raw)
        private.public_key().verify(encode_dss_signature(values.mpint(), values.mpint()), data, ec.ECDSA(digest()))
    for flags, wanted, rsa_digest in (
        (ssh.RSA_SHA2_256, b"rsa-sha2-256", hashes.SHA256),
        (6, b"rsa-sha2-512", hashes.SHA512),
    ):
        algorithm, raw = signature_of(agent.answer(sign_request(keys[-1].blob, data, flags)))
        assert algorithm == wanted
        rsa_key.public_key().verify(raw, data, padding.PKCS1v15(), rsa_digest())
    # never SHA-1: an RSA request without a SHA-2 flag is refused and counted
    assert agent.answer(sign_request(keys[-1].blob, data)) == ssh.ANSWER_FAILURE
    assert (keys[-1].signatures, keys[-1].refused) == (2, 1)
    assert keys[0].signatures == 1


def test_the_agent_refuses_everything_else() -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    agent = ssh.Agent([key(edwards)])
    other = blob_of(ed25519.Ed25519PrivateKey.generate())
    for refused in (
        sign_request(other, b"data"),  # a key it does not hold
        message(17, ssh.string(b"ssh-ed25519")),  # add a key
        message(18, ssh.string(blob_of(edwards))),  # remove a key
        message(19),  # remove all keys
        message(22, ssh.string(b"secret")),  # lock
        message(ssh.EXTENSION, ssh.string(b"query")),
        message(ssh.REQUEST_IDENTITIES, b"x"),  # trailing bytes
        message(ssh.SIGN_REQUEST, ssh.string(b"short")),  # a message that ends before its fields
        b"",
    ):
        assert agent.answer(refused) == ssh.ANSWER_FAILURE, refused


def test_a_key_with_hosts_signs_only_for_a_bound_session_to_those_hosts() -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    hosts = [
        ed25519.Ed25519PrivateKey.generate(),
        ec.generate_private_key(ec.SECP256R1()),
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
    ]
    stranger = ed25519.Ed25519PrivateKey.generate()
    entries = "\n".join(f"h{n}.example.com {public_line(host)}" for n, host in enumerate(hosts))
    found = key(edwards, entries)
    session = b"session-id-of-the-connection"
    request = sign_request(found.blob, userauth(session))
    # no bind: no signature
    assert ssh.Agent([found]).answer(request) == ssh.ANSWER_FAILURE
    # a bind to each host of the owner, verified: the authentication of exactly that session is signed
    for host in hosts:
        agent = ssh.Agent([found])
        assert agent.answer(bind(host, session)) == ssh.ANSWER_SUCCESS
        algorithm, raw = signature_of(agent.answer(request))
        assert algorithm == b"ssh-ed25519"
        edwards.public_key().verify(raw, userauth(session))
        # another session's request, data that is no authentication, data that ends early: refused
        assert agent.answer(sign_request(found.blob, userauth(b"another"))) == ssh.ANSWER_FAILURE
        assert agent.answer(sign_request(found.blob, ssh.string(session) + b"\x05")) == ssh.ANSWER_FAILURE
        assert agent.answer(sign_request(found.blob, b"\x00")) == ssh.ANSWER_FAILURE
        assert agent.answer(sign_request(found.blob, ssh.string(session))) == ssh.ANSWER_FAILURE
    # a host outside the entries, at the last or at an earlier hop
    agent = ssh.Agent([found])
    assert agent.answer(bind(stranger, session)) == ssh.ANSWER_SUCCESS
    assert agent.answer(request) == ssh.ANSWER_FAILURE
    agent = ssh.Agent([found])
    assert agent.answer(bind(stranger, b"hop", forwarding=True)) == ssh.ANSWER_SUCCESS
    assert agent.answer(bind(hosts[0], session)) == ssh.ANSWER_SUCCESS
    assert agent.answer(request) == ssh.ANSWER_FAILURE
    # a forwarding as the last bind: the remote end has not bound its own session yet
    agent = ssh.Agent([found])
    assert agent.answer(bind(hosts[0], session, forwarding=True)) == ssh.ANSWER_SUCCESS
    assert agent.answer(request) == ssh.ANSWER_FAILURE
    # a forwarding through an owner's host to another: signed
    agent = ssh.Agent([found])
    assert agent.answer(bind(hosts[0], b"hop", forwarding=True)) == ssh.ANSWER_SUCCESS
    assert agent.answer(bind(hosts[1], session)) == ssh.ANSWER_SUCCESS
    assert signature_of(agent.answer(request))[0] == b"ssh-ed25519"
    assert found.refused == 4 * len(hosts) + 4
    # a key without hosts signs for any host, also without a bind
    assert signature_of(ssh.Agent([key(edwards)]).answer(sign_request(found.blob, b"anything")))[0] == b"ssh-ed25519"


def test_a_bind_that_does_not_verify_ends_the_signatures_of_the_connection() -> None:
    edwards = ed25519.Ed25519PrivateKey.generate()
    hosts = [ed25519.Ed25519PrivateKey.generate(), ec.generate_private_key(ec.SECP256R1())]
    hosts.append(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    entries = "\n".join(f"h{n}.example.com {public_line(host)}" for n, host in enumerate(hosts))
    found = key(edwards, entries)
    session = b"session"
    request = sign_request(found.blob, userauth(session))
    for host in hosts:
        agent = ssh.Agent([found])
        forged = host_sign(host, b"another session")
        assert agent.answer(bind(host, session, signature=forged)) == ssh.ANSWER_FAILURE
        assert agent.bind_failed
        assert agent.answer(bind(host, session)) == ssh.ANSWER_SUCCESS  # a later valid bind does not lift it
        assert agent.answer(request) == ssh.ANSWER_FAILURE
    # signatures of another algorithm than the host key's, an RSA host key signing with SHA-1, a garbled blob
    wrong = [
        ssh.string(b"ssh-rsa") + ssh.string(b"x"),
        ssh.string(b"ecdsa-sha2-nistp256") + ssh.string(b"x"),
        ssh.string(b"x"),
    ]
    for host in hosts:
        for signature in wrong:
            agent = ssh.Agent([found])
            assert agent.answer(bind(host, session, signature=signature)) == ssh.ANSWER_FAILURE
    unknown = message(
        ssh.EXTENSION,
        ssh.string(ssh.SESSION_BIND),
        ssh.string(ssh.string(b"ssh-unknown") + ssh.string(b"k")),
        ssh.string(session),
        ssh.string(b""),
        b"\x00",
    )
    assert ssh.Agent([found]).answer(unknown) == ssh.ANSWER_FAILURE
    # trailing bytes after a bind, and more binds than OpenSSH keeps
    assert ssh.Agent([found]).answer(bind(hosts[0], session) + b"x") == ssh.ANSWER_FAILURE
    agent = ssh.Agent([found])
    for n in range(ssh.MAX_BINDS):
        assert agent.answer(bind(hosts[0], f"s{n}".encode())) == ssh.ANSWER_SUCCESS
    assert agent.answer(bind(hosts[0], session)) == ssh.ANSWER_FAILURE


def test_a_bind_with_a_session_id_beyond_the_bound_fails_and_keeps_nothing() -> None:
    """Review 1 of #921: a bind's session ID is at most `MAX_SESSION_ID` bytes (OpenSSH's bound): a longer one fails
    the bind, is not kept, and no signature of a key with hosts follows on the connection."""
    edwards, host = ed25519.Ed25519PrivateKey.generate(), ed25519.Ed25519PrivateKey.generate()
    found = key(edwards, f"h.example.com {public_line(host)}")
    longest = bytes(ssh.MAX_SESSION_ID)
    agent = ssh.Agent([found])
    assert agent.answer(bind(host, longest)) == ssh.ANSWER_SUCCESS
    assert signature_of(agent.answer(sign_request(found.blob, userauth(longest))))[0] == b"ssh-ed25519"
    agent = ssh.Agent([found])
    assert agent.answer(bind(host, longest + b"x")) == ssh.ANSWER_FAILURE
    assert (agent.bind_failed, agent.binds) == (True, [])
    assert agent.answer(sign_request(found.blob, userauth(longest + b"x"))) == ssh.ANSWER_FAILURE


@pytest.mark.parametrize("flag", [True, False, None])
def test_the_hubs_answer_says_whether_the_key_serves_only_a_vm_of_the_session(
    store_dsn: str, flag: bool | None
) -> None:
    """ADR-904 decision 9 (decision of the main agent of stage S1d): the hub's answer carries `session_vm_only` for the
    tool `ssh`; the device keeps it with the key and carries it out (an answer without it: not asked for)."""
    edwards = ed25519.Ed25519PrivateKey.generate()

    async def run_it(env: Env) -> None:
        found = record(ssh_body(edwards), kind="ssh_key", item_id=FIRST)
        extra = {} if flag is None else {"session_vm_only": flag}
        serve_use(env.hub, [(200, use_answer(found, **extra))])
        [opened] = await ssh.open_keys(env.context, SESSION, [FIRST])
        assert opened.session_vm_only is (flag is True)

    run(store_dsn, run_it)


def test_the_wire_helpers() -> None:
    assert ssh.mpint(0) == bytes(4)
    assert ssh.mpint(0x80) == ssh.string(b"\x00\x80")
    assert ssh.Reader(ssh.mpint(0x80)).mpint() == 0x80
    with pytest.raises(ssh._Short):
        ssh.Reader(b"\x00").uint32()
