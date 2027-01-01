"""The refusals of `register --own-account`, `recover` and `agents confirm` (rule E-27, KOR-62; `agent_platform.alone`)
that the real-hub suite (`realhub/test_alone.py`) cannot provoke: malformed inputs, answers of a hub that does not
fit the request, and failures that are passed on unchanged. The hub is replaced by a scripted `anon_request`."""

from __future__ import annotations

import inspect
import io
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import account as account_module
from agent_platform import alone, cli, orgs, vmsize
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.bundle import RECOVERY_SLOT, seal_bundle
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.kdf import kek_from_recovery_code
from agent_runner.crypto.recovery import format_recovery_code, generate_recovery_code

ORIGIN = "http://localhost:8787"
HUB_KEY = {"id": "hub-1", "public_key": b64u_encode(bytes(32))}
ROOT = b64u_encode(bytes(range(32)))
Answer = Callable[[str, str, Any], dict[str, Any]]


def invite_link() -> str:
    return f"{ORIGIN}/invite#{invite_format.format_code(secrets.token_bytes(16))}"


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home.from_env({"AGENT_PLATFORM_HOME": str(tmp_path / "home"), "AGENT_PLATFORM_SECURITY": "/nonexistent"})


def script(monkeypatch: pytest.MonkeyPatch, answer: Answer, root: object = ROOT) -> list[tuple[str, str]]:
    """Replace the hub: `answer(method, path, body)` gives each anonymous answer; the calls made."""
    calls: list[tuple[str, str]] = []

    def request(origin: str, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        assert origin == ORIGIN
        calls.append((method, path))
        return answer(method, path, body)

    monkeypatch.setattr(alone, "anon_request", request)
    monkeypatch.setattr(alone, "hub_config", lambda origin: (HUB_KEY, root))
    return calls


def register(home: Home, **changes: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"invite": invite_link(), "display_name": "Bot", "name": "Bot", "host": "box"}
    return alone.register_own(home, **{**options, **changes})


def refusal(work: Callable[[], object]) -> PlatformError:
    with pytest.raises(PlatformError) as refused:
        work()
    return refused.value


def test_register_refuses_bad_names_and_a_bad_root_key_before_anything_is_created(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = script(monkeypatch, lambda method, path, body: {"scope": "platform"})
    assert refusal(lambda: register(home, display_name=" 　 ")).code == "invalid_argument"
    assert refusal(lambda: register(home, name="n" * 65)).code == "invalid_argument"
    assert calls == []
    assert refusal(lambda: register(home, root_key="short")).code == "invalid_argument"
    assert ("POST", "/v1/agent-accounts") not in calls


def test_register_looks_the_invitation_up_with_the_proof_of_its_code(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[Any] = []

    def answer(method: str, path: str, body: Any) -> dict[str, Any]:
        sent.append(body)
        return {"registered": True}

    script(monkeypatch, answer)
    code = secrets.token_bytes(16)
    refusal(lambda: register(home, invite=f"{ORIGIN}/invite#{invite_format.format_code(code)}"))
    found = invite_format.invite_secrets(code)
    assert sent == [{"invite_id": found.invite_id, "lookup_sig": invite_format.sign_lookup(found)}]
    invite_format.verify_lookup(b64u_decode(found.pk_inv), found.invite_id, sent[0]["lookup_sig"])


def test_register_checks_the_invitation_and_the_hubs_answers(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    script(monkeypatch, lambda method, path, body: {"registered": True})
    taken = refusal(lambda: register(home))
    assert (taken.code, taken.fields["hub_error"]) == ("hub_refused", "invite_registered")
    script(monkeypatch, lambda method, path, body: {"scope": "device"})
    assert refusal(lambda: register(home)).fields["reason"] == "response_invalid"
    script(monkeypatch, lambda method, path, body: {"scope": "platform"}, root=None)
    assert refusal(lambda: register(home)).fields["reason"] == "root_key"
    answers = {"/v1/invites/lookup": {"scope": "org"}, "/v1/agent-accounts": {"user_id": uuid7(), "agent_id": "x"}}
    script(monkeypatch, lambda method, path, body: answers[path])
    assert refusal(lambda: register(home)).fields["reason"] == "response_invalid"
    assert not (home.path / "state.json").exists()


@dataclass
class Begun:
    """A recovery code and the answer of `recovery/begin` for it."""

    code: bytes = field(default_factory=generate_recovery_code)
    user: str = field(default_factory=uuid7)

    def answer(self) -> dict[str, Any]:
        identity = alone.new_identity()
        sealed = seal_bundle(kek_from_recovery_code(self.code), self.user, RECOVERY_SLOT, identity)
        return {"user_id": self.user, "bundle_ct": sealed, "challenge": b64u_encode(bytes(32))}


def recover(home: Home, code: bytes, **changes: Any) -> dict[str, Any]:
    options = {"hub": ORIGIN, "code_text": format_recovery_code(code), "name": "Bot", "host": "box"}
    return alone.recover(home, **{**options, **changes})


def test_recover_refuses_bad_inputs_and_passes_other_refusals_on(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    begun = Begun()
    calls = script(monkeypatch, lambda method, path, body: begun.answer())
    assert refusal(lambda: recover(home, begun.code, hub="ftp://x")).code == "invalid_argument"
    assert refusal(lambda: recover(home, begun.code, code_text="nonsense")).code == "invalid_argument"
    assert refusal(lambda: recover(home, begun.code, host="")).code == "invalid_argument"
    assert calls == []

    def limited(method: str, path: str, body: Any) -> dict[str, Any]:
        raise PlatformError("hub_refused", hub_error="rate_limited", status=429)

    script(monkeypatch, limited)
    assert refusal(lambda: recover(home, begun.code)).fields["hub_error"] == "rate_limited"
    script(monkeypatch, lambda method, path, body: {**begun.answer(), "user_id": "nobody"})
    assert refusal(lambda: recover(home, begun.code)).fields["reason"] == "recovery_bundle_invalid"
    script(monkeypatch, lambda method, path, body: begun.answer())
    assert refusal(lambda: recover(home, Begun(user=begun.user).code)).fields["reason"] == "recovery_bundle_invalid"


def test_recover_checks_the_finish(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    begun = Begun()

    def finish_refused(method: str, path: str, body: Any) -> dict[str, Any]:
        if path == "/v1/recovery/begin":
            return begun.answer()
        raise PlatformError("hub_refused", hub_error="signature_invalid", status=401)

    script(monkeypatch, finish_refused)
    assert refusal(lambda: recover(home, begun.code)).fields["hub_error"] == "signature_invalid"
    answers = {"/v1/recovery/begin": begun.answer(), "/v1/recovery/finish": {"user_id": begun.user, "agent_id": "x"}}
    script(monkeypatch, lambda method, path, body: answers[path])
    assert refusal(lambda: recover(home, begun.code)).fields["reason"] == "response_invalid"


@pytest.mark.parametrize("person", [True, False])
def test_recover_beside_a_passkey_keeps_the_code(home: Home, monkeypatch: pytest.MonkeyPatch, person: bool) -> None:
    """The code of an account with a passkey stays the person's (ADR-5003); an account of an agent alone gets a new one."""
    begun = Begun()

    def hub(method: str, path: str, body: Any) -> dict[str, Any]:
        if path == "/v1/recovery/begin":
            return begun.answer()
        return {"user_id": begun.user, "agent_id": body["agent"]["agent_id"]}

    def call(self: Any, method: str, path: str, body: Any = None) -> dict[str, Any]:
        assert (method, path) == ("GET", "/v1/agent/me")
        return {"identity": "user", "migrate": person}

    script(monkeypatch, hub)
    monkeypatch.setattr(alone.Account, "call", call)
    monkeypatch.setattr(alone, "recovery_new", lambda account, environ: {"recovery_code": "new"})
    found = recover(home, begun.code)
    assert home.load()["agent_id"] == found["agent_id"]
    assert {key: found[key] for key in found if key.startswith("recovery")} == (
        {"recovery_code_kept": True} if person else {"recovery_code": "new"}
    )


def test_register_and_recover_never_replace_a_pairing_silently(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-082 section 9.14: a computer that holds a pairing (of any account) keeps it unless `--replace --reason`;
    the refusal comes before anything reaches the hub."""
    alone.Sealed(uuid7(), alone.new_identity(), "Bot", "box").store(home, ORIGIN, HUB_KEY, ROOT)
    held = home.load()["agent_id"]
    begun = Begun()
    calls = script(monkeypatch, lambda method, path, body: begun.answer())
    for refused in (refusal(lambda: register(home)), refusal(lambda: recover(home, begun.code))):
        assert (refused.code, refused.fields["agent_id"]) == ("already_paired", held)
    assert refusal(lambda: recover(home, begun.code, replace=True)).fields["reason"] == "replace_reason"
    assert calls == []
    assert home.load()["agent_id"] == held
    # on purpose: the guard lets it through (the hub's answers decide the rest)
    script(monkeypatch, lambda method, path, body: {"registered": True})
    taken = refusal(lambda: register(home, replace=True, reason="a new account"))
    assert (taken.code, taken.fields["hub_error"]) == ("hub_refused", "invite_registered")


def test_the_recover_command_needs_a_code(tmp_path: Path) -> None:
    out = io.StringIO()
    environ = {"AGENT_PLATFORM_HOME": str(tmp_path / "home")}
    assert cli.run(["recover", "--hub", ORIGIN], environ, io.StringIO(" \n"), out) == 1
    assert '"error": "invalid_argument"' in out.getvalue()


def test_storing_a_new_agent_replaces_the_previous_state(home: Home) -> None:
    identity = alone.new_identity()
    first = alone.Sealed(uuid7(), identity, "Bot", "box")
    first.store(home, ORIGIN, HUB_KEY, ROOT)
    assert not home.replacements_file.exists()  # nothing was replaced
    second = alone.Sealed(first.user_id, identity, "Bot", "box")
    second.store(home, ORIGIN, HUB_KEY, ROOT, reason="recover")
    assert home.load()["agent_id"] == second.agent_id
    # never silent (ADR-082 section 9.14): the replaced agent and why, kept apart from the state
    [line] = [json.loads(text) for text in home.replacements_file.read_text().splitlines()]
    assert (line["replaced"], line["agent_id"], line["reason"]) == (first.agent_id, second.agent_id, "recover")
    # a damaged state is replaced as well, and journaled without an agent it could name
    home.state_file.write_text("{not json")
    third = alone.Sealed(first.user_id, identity, "Bot", "box")
    third.store(home, ORIGIN, HUB_KEY, ROOT, reason="damaged")
    last = json.loads(home.replacements_file.read_text().splitlines()[-1])
    assert (last["replaced"], last["agent_id"], last["reason"]) == (None, third.agent_id, "damaged")
    assert home.load()["agent_id"] == third.agent_id


# --- agents confirm ---


@dataclass
class FakeAccount:
    """The paired account `confirm` works on (an account of an agent alone without organizations): the signed
    `GET /v1/agent-pairings/{id}` answers `found()`, `POST /v1/me/agents` `answer(body)`."""

    home: Home
    platform_root: str | None = ROOT
    posted: list[dict[str, Any]] = field(default_factory=list)
    answer: Callable[[dict[str, Any]], dict[str, Any]] = lambda body: {"agent_id": body["pairing_id"]}
    found: Callable[[], dict[str, Any]] = dict
    looked: list[str] = field(default_factory=list)
    passkeys: list[dict[str, Any]] = field(default_factory=list)
    origin: str = ORIGIN
    user_id: str = field(default_factory=uuid7)
    agent_id: str = field(default_factory=uuid7)
    identity: Any = field(default_factory=alone.new_identity)
    """The account's identity (mode "user"); None for an agent with its own identity (mode "own")."""
    agent: Any = field(default_factory=agent_crypto.new_agent)
    person: Any = field(default_factory=alone.new_identity)
    """The user's identity of an agent with its own one: the tool knows its public keys alone."""
    cert: str = ""
    state: dict[str, Any] = field(default_factory=dict)
    confirming_chain = account_module.Account.confirming_chain
    stated_access = account_module.Account.stated_access

    @property
    def user_pub(self) -> dict[str, str]:
        return dict((self.identity or self.person).public())

    @property
    def signer(self) -> Any:
        return self.identity or self.agent

    def user_sig_public(self) -> bytes:
        return b64u_decode(self.user_pub["sig"], 32)

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if method == "GET":
            self.looked.append(path)
            return self.found()
        assert body is not None
        self.posted.append(body)
        return self.answer(body)

    def user_kem_public(self) -> bytes:
        return b64u_decode(self.user_pub["kem"], 32)

    def me(self) -> dict[str, Any]:
        return {"orgs": [], "passkeys": self.passkeys}

    def cred_keys(self) -> dict[int, bytes]:
        return {}


@dataclass
class Remote:
    """A remote pairing of a new agent at the hub: its link and agent code."""

    pairing_id: str = field(default_factory=uuid7)
    agent: Any = field(default_factory=agent_crypto.new_agent)
    nonce: bytes = field(default_factory=lambda: secrets.token_bytes(16))

    @property
    def fp(self) -> str:
        return agent_crypto.fingerprint(self.agent.kem_public(), self.agent.sig_public())

    def link(self, **changes: str) -> str:
        fields = {"p": self.pairing_id, "f": self.fp, "m": "remote", "a": "Bot", "h": "box", **changes}
        return f"{ORIGIN}/connect#" + "&".join(f"{key}={value}" for key, value in fields.items())

    def code(self) -> str:
        return agent_crypto.format_code(agent_crypto.agent_code(self.pairing_id, self.fp, self.nonce, ORIGIN))

    def lookup(self, **changes: object) -> dict[str, Any]:
        found = {
            "pairing_id": self.pairing_id,
            "pub": self.agent.public(),
            "state": "open",
            "remote": True,
            "nonce": b64u_encode(self.nonce),
            "gen": 1,
        }
        return {**found, **changes}


def confirm(account: FakeAccount, link: str, code: str) -> dict[str, Any]:
    return alone.confirm(account, link=link, code=code)  # type: ignore[arg-type]


def test_confirm_refuses_links_that_are_no_remote_pairing_of_this_hub(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairing = Remote()
    account = FakeAccount(home, found=pairing.lookup)
    for link in (
        pairing.link() + "&p=" + pairing.pairing_id,
        pairing.link(m="loopback"),
        pairing.link(p="not-a-uuid"),
        pairing.link().replace("&h=box", ""),
        pairing.link(a="%E2%80%AE"),
        pairing.link(v="2"),
        pairing.link(v="33"),
        pairing.link(x="1"),
        pairing.link().replace("/connect#", "/connect?x=1#"),
        pairing.link().replace(ORIGIN, "https://elsewhere.example"),
    ):
        with pytest.raises(PlatformError) as refused:
            confirm(account, link, pairing.code())
        assert refused.value.code == "invalid_argument"
    assert refusal(lambda: confirm(account, pairing.link(), "short")).code == "invalid_argument"
    assert alone.parse_connect_link(pairing.link(v="3"), ORIGIN)["v"] == "3"  # what a tool from ADR-5003 on adds
    assert account.looked == []


def test_confirm_needs_the_open_remote_pairing_of_the_link(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    pairing = Remote()
    account = FakeAccount(home)
    changed: list[dict[str, object]] = [
        {"state": "confirmed"},
        {"remote": None},
        {"pub": None},
        {"nonce": "x"},
        {"gen": None},
        {"gen": True},
        {"gen": 0},
    ]
    for changes in changed:
        found = pairing.lookup(**changes)
        account.found = lambda found=found: found  # type: ignore[misc]
        with pytest.raises(PlatformError) as refused:
            confirm(account, pairing.link(), pairing.code())
        assert refused.value.fields["reason"] == "pairing_mismatch"
    assert account.posted == []


def test_confirm_needs_the_root_key_and_checks_the_hubs_answer(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    pairing = Remote()
    no_root = FakeAccount(home, None, found=pairing.lookup)
    assert refusal(lambda: confirm(no_root, pairing.link(), pairing.code())).code == "state_damaged"

    def refused(body: dict[str, Any]) -> dict[str, Any]:
        raise PlatformError("hub_refused", hub_error="pairing_unknown", status=404)

    passed_on = refusal(
        lambda: confirm(FakeAccount(home, answer=refused, found=pairing.lookup), pairing.link(), pairing.code())
    )
    assert passed_on.fields["hub_error"] == "pairing_unknown"

    def forbidden(body: dict[str, Any]) -> dict[str, Any]:
        raise PlatformError("hub_refused", hub_error="forbidden", status=403)

    # an account that has a passkey by now: the new form, which the hub refuses from an agent
    with_passkey = FakeAccount(home, answer=forbidden, found=pairing.lookup, passkeys=[{"credential_id": "x"}])
    assert refusal(lambda: confirm(with_passkey, pairing.link(), pairing.code())).code == "not_own_account"
    assert {"cert", "user_ct", "batches"} <= set(with_passkey.posted[0])
    assert "bundle_ct" not in with_passkey.posted[0]
    other = FakeAccount(home, answer=lambda body: {"agent_id": uuid7()}, found=pairing.lookup)
    assert refusal(lambda: confirm(other, pairing.link(), pairing.code())).fields["reason"] == "response_invalid"
    # an account of an agent alone hands its identity to the successor (ADR-082 section 7)
    assert "bundle_ct" in other.posted[0]
    assert "cert" not in other.posted[0]


def own_account(home: Home, pairing: Remote, *, access: str | None = "full", **options: Any) -> FakeAccount:
    """An agent with its own identity on the account of a person, whose certificate names `access`."""
    made = FakeAccount(home, identity=None, found=pairing.lookup, passkeys=[{"credential_id": "x"}], **options)
    made.state["gen"] = 1
    version = agent_crypto.CERT_VERSION if access is None else agent_crypto.CERT_VERSION_ACCESS
    made.cert = agent_crypto.sign_cert(
        made.person.sig, made.agent_id, made.agent.public(), made.user_id, 1, version=version, access=access
    )
    return made


def test_an_agent_with_full_access_confirms_with_its_own_key(home: Home) -> None:
    """ADR-5003: on the account of a person the agent signs the certificate itself. It names the agent as the one it
    comes from, and the chain leads to the person's signature; the identity of the person is nowhere."""
    pairing = Remote()
    account = own_account(home, pairing)
    done = confirm(account, pairing.link(v="4"), pairing.code())
    assert (done["agent_id"], done["confirmed_by"]) == (pairing.pairing_id, account.agent_id)
    [posted] = account.posted
    assert "bundle_ct" not in posted
    chain = account_module.Account.confirming_chain(cast(Any, account))
    assert [link["id"] for link in chain] == [account.agent_id]
    proven: dict[str, Any] = {
        "agent_id": pairing.pairing_id,
        "pub": pairing.agent.public(),
        "user_id": account.user_id,
        "gen": 1,
    }
    person = account.person.sig_public()
    assert agent_crypto.chained_access(person, posted["cert"], chain, **proven) == "full"
    with pytest.raises(CryptoError):
        agent_crypto.cert_access(person, posted["cert"], **proven)


@pytest.mark.parametrize("access", [None, "session"])
def test_an_agent_whose_certificate_does_not_prove_full_access_confirms_none(home: Home, access: str | None) -> None:
    pairing = Remote()
    account = own_account(home, pairing, access=access)
    refused = refusal(lambda: confirm(account, pairing.link(v="4"), pairing.code()))
    assert (refused.code, refused.fields["reason"]) == ("not_own_account", "access_unproven")
    assert account.posted == []


@pytest.mark.parametrize("form", [{}, {"v": "3"}])
def test_a_new_agent_whose_tool_reads_no_chain_is_not_confirmed(home: Home, form: dict[str, str]) -> None:
    pairing = Remote()
    account = own_account(home, pairing)
    refused = refusal(lambda: confirm(account, pairing.link(**form), pairing.code()))
    assert (refused.code, refused.fields["reason"]) == ("pairing_failed", "agent_outdated")
    assert account.posted == []


# --- a lost answer and a failed organization step ---


class Closing:
    """An account that is only opened, asked for its settings and closed."""

    def me(self) -> dict[str, Any]:
        return {"settings": {"locale": "de"}}

    def close(self) -> None:
        return None


def accepting(user: list[str]) -> Answer:
    """A hub that accepts the registration (the IDs of the body echoed back)."""

    def answer(method: str, path: str, body: Any) -> dict[str, Any]:
        if path == "/v1/invites/lookup":
            return {"scope": "platform"}
        user.append(body["user_id"])
        return {"user_id": body["user_id"], "agent_id": body["agent"]["agent_id"]}

    return answer


@pytest.mark.parametrize("code", ["hub_unreachable", "hub_timeout"])
def test_a_lost_answer_is_asked_again_with_the_identical_body(
    home: Home, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    bodies: list[Any] = []
    answer_of = accepting([])

    def lossy(method: str, path: str, body: Any) -> dict[str, Any]:
        if path == "/v1/agent-accounts":
            bodies.append(body)
            if len(bodies) == 1:
                raise PlatformError(code)
        return answer_of(method, path, body)

    script(monkeypatch, lossy)
    monkeypatch.setattr(alone, "_found_or_join", lambda *args: {"org_id": "org"})
    made = register(home)
    assert len(bodies) == 2
    assert bodies[0] == bodies[1]
    assert made["org_id"] == "org"

    def refusing(method: str, path: str, body: Any) -> dict[str, Any]:
        if path == "/v1/agent-accounts":
            raise PlatformError("hub_refused", hub_error="signature_invalid", status=401)
        return answer_of(method, path, body)

    script(monkeypatch, refusing)
    # this computer holds the account just made: another one replaces it only on purpose (ADR-082 section 9.14)
    assert refusal(lambda: register(home)).code == "already_paired"
    refused = refusal(lambda: register(home, replace=True, reason="another account"))
    assert refused.fields["hub_error"] == "signature_invalid"


def test_a_failed_organization_step_keeps_the_account_and_the_same_command_resumes_it(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    users: list[str] = []
    calls = script(monkeypatch, accepting(users))
    monkeypatch.setattr(account_module.Account, "open", classmethod(lambda cls, home: Closing()))

    def failing(*args: Any) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(alone, "genesis", failing)
    link = invite_link()
    first = register(home, invite=link)
    assert (first["org_id"], first["org_failure"], first["next"]) == (None, "hub_unreachable", alone.NEXT_ORG_PENDING)
    assert first["secret_fields"] == ["recovery_code"]
    assert home.load()[alone.OWN_INVITE]
    named: list[tuple[str, str]] = []

    def founded(account: Any, org_name: str, member: str, invite: str) -> dict[str, Any]:
        named.append((org_name, member))
        return {"org_id": "org", "default_wg": "wg", "session_vm_cpus": vmsize.SESSION_DEFAULT}

    monkeypatch.setattr(alone, "genesis", founded)
    before = len(calls)
    resumed = register(home, invite=link)
    # the private organization (and its default workgroup, `genesis`) is named "Privat <display name>"
    assert named == [("Privat Bot", "Bot")]
    assert calls[before:] == []
    assert (resumed["user_id"], resumed["org_id"], resumed["default_wg"]) == (users[0], "org", "wg")
    # owner decision of 2026-12-14: its session VM got 4 cores, shown in the result (the admin changes it later)
    assert resumed["session_vm_cpus"] == vmsize.SESSION_DEFAULT == 4
    assert inspect.signature(orgs.genesis).parameters["session_vm_cpus"].default == vmsize.SESSION_DEFAULT
    assert "recovery_code" not in resumed
    assert alone.OWN_INVITE not in home.load()
    # another invitation (or another hub) is a new registration, not a resumption
    assert alone._pending_account(home, ORIGIN, "other") is None


def test_an_org_invitation_is_joined(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = accepting([])
    script(
        monkeypatch, lambda method, path, body: {"scope": "org"} if "lookup" in path else answers(method, path, body)
    )
    monkeypatch.setattr(account_module.Account, "open", classmethod(lambda cls, home: Closing()))
    monkeypatch.setattr(alone, "org_join", lambda account, link, member: {"org_id": "team", "role": "member"})
    assert register(home)["role"] == "member"


def test_the_register_command_refuses_mixed_options(tmp_path: Path) -> None:
    environ = {"AGENT_PLATFORM_HOME": str(tmp_path / "home"), "AGENT_PLATFORM_INVITE": invite_link()}
    for extra in (["--own-account", "--remote"], ["--own-account", "--replace-pending"], ["--platform-root-key", ROOT]):
        out = io.StringIO()
        assert cli.run(["register", "--display-name", "Bot", *extra], environ, io.StringIO(""), out) == 1
        assert '"error": "invalid_argument"' in out.getvalue()
