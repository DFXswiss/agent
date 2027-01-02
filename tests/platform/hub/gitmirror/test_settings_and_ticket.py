"""U-HUB-gitmirror (ADR-4717): the two settings of the Git mirror, the form of its tickets and which registration gets
one."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_core.signing import HubSigner, b64url_decode
from agent_gitmirror import ticket as service
from agent_hub import config
from agent_hub.config import ConfigError, GitMirror, load_config
from agent_hub.gitmirror import grant, ticket
from tests.platform.hub.conftest import hub_environ

ORIGIN = "https://mirror.example:8443"
SIGNER = HubSigner.from_seed_hex("hub-test", "07" * 32)
DEVICE, OPERATION = "01a2cb43-0000-7000-8000-0000000000d1", "01a2cb43-0000-7000-8000-0000000000e1"
HOLDER = {key: f"01a2cb43-0000-7000-8000-0000000000f{n}" for n, key in enumerate(("org", "wg", "task", "session"))}
NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
MIRROR = GitMirror(ORIGIN, frozenset({"example-org/one"}))


def claims(text: str, signer: HubSigner = SIGNER, label: bytes = b"agent-git-mirror-ticket-v1") -> dict[str, Any]:
    """The payload of a ticket whose signature the hub's public key verifies over `label`, a zero byte and the JSON."""
    payload, signature = text.split(".")
    raw, signed = b64url_decode(payload), b64url_decode(signature)
    assert raw is not None
    assert signed is not None
    Ed25519PublicKey.from_public_bytes(signer.public_key).verify(signed, label + b"\x00" + raw)
    found: dict[str, Any] = json.loads(raw)
    assert raw == json.dumps(found, sort_keys=True, separators=(",", ":")).encode()
    return found


# -- the settings -----------------------------------------------------------------------------------------------------


def test_without_an_origin_there_is_no_mirror_whatever_the_repositories_say() -> None:
    assert load_config(hub_environ()).git_mirror is None
    assert load_config(hub_environ(AGENT_HUB_GIT_MIRROR_REPOS="Example-Org/One")).git_mirror is None
    assert {config.GIT_MIRROR_ORIGIN, config.GIT_MIRROR_REPOS} <= config.KNOWN_VARIABLES


def test_the_coordinated_and_the_further_repositories_are_covered() -> None:
    found = load_config(
        hub_environ(
            AGENT_HUB_GIT_MIRROR_ORIGIN=ORIGIN,
            AGENT_HUB_GIT_MIRROR_REPOS=" Example-Org/One, ,example-org/two,",
            AGENT_HUB_CORE_REPO_ALIASES="api=Example-Org/Aliased",
        )
    ).git_mirror
    assert found is not None
    assert found.origin == ORIGIN
    assert {"example-org/one", "example-org/two", "example-org/aliased", "dfxswiss/agent"} <= found.repos
    assert all(repo == repo.lower() for repo in found.repos)
    alone = load_config(hub_environ(AGENT_HUB_GIT_MIRROR_ORIGIN="http://127.0.0.1:8095")).git_mirror
    assert alone is not None
    assert "dfxswiss/agent" in alone.repos


@pytest.mark.parametrize("value", ["one", "a/b/c", "a/b,https://example.org/x", "-a/b"])
def test_a_list_of_repositories_out_of_form_stops_the_start_without_naming_a_value(value: str) -> None:
    with pytest.raises(ConfigError, match=r"AGENT_HUB_GIT_MIRROR_REPOS must be comma-separated owner/name$"):
        load_config(hub_environ(AGENT_HUB_GIT_MIRROR_REPOS=value))


@pytest.mark.parametrize(
    "value", ["mirror.example", "ftp://mirror.example", f"{ORIGIN}/", f"{ORIGIN}/x", "https://u@mirror.example"]
)
def test_an_origin_out_of_form_stops_the_start(value: str) -> None:
    with pytest.raises(ConfigError, match="AGENT_HUB_GIT_MIRROR_ORIGIN must be an http"):
        load_config(hub_environ(AGENT_HUB_GIT_MIRROR_ORIGIN=value))


def test_the_host_of_the_origin_has_the_length_a_runner_takes() -> None:
    """The contract and the runner take 253 characters; with a longer one every device would refuse the hub's answer."""
    longest = f"https://{'m' * 253}:8443"
    found = load_config(hub_environ(AGENT_HUB_GIT_MIRROR_ORIGIN=longest)).git_mirror
    assert found is not None
    assert found.origin == longest
    with pytest.raises(ConfigError, match=r"AGENT_HUB_GIT_MIRROR_ORIGIN must be an http.*at most 253 characters$"):
        load_config(hub_environ(AGENT_HUB_GIT_MIRROR_ORIGIN=f"https://{'m' * 254}:8443"))


def test_a_hub_reached_with_tls_names_no_mirror_without_it() -> None:
    environ = hub_environ(
        AGENT_HUB_PUBLIC_URL="https://hub.example", AGENT_HUB_GIT_MIRROR_ORIGIN="http://mirror.example"
    )
    with pytest.raises(ConfigError, match="AGENT_HUB_GIT_MIRROR_ORIGIN must be https on a hub"):
        load_config(environ)
    found = load_config({**environ, "AGENT_HUB_GIT_MIRROR_ORIGIN": ORIGIN}).git_mirror
    assert found is not None


# -- the tickets ------------------------------------------------------------------------------------------------------


def test_a_read_ticket_names_one_repository_device_and_operation_for_five_minutes() -> None:
    text = ticket.fetch(SIGNER, "example-org/one", device=DEVICE, operation=OPERATION, now=1000.9)
    assert claims(text) == {
        "v": 1,
        "use": "git.fetch",
        "repo": "example-org/one",
        "device": DEVICE,
        "op": OPERATION,
        "exp": 1300,
    }
    assert len(text) <= 2048


def test_a_signal_ticket_names_the_repository_for_a_minute() -> None:
    text = ticket.sync(SIGNER, "example-org/one", now=1000.9)
    assert claims(text) == {"v": 1, "use": "git.sync", "repo": "example-org/one", "exp": 1060}


def test_the_signature_holds_for_this_label_only() -> None:
    text = ticket.sync(SIGNER, "example-org/one", now=0)
    for label in (b"", b"agent-relay-ticket-v1"):
        with pytest.raises(InvalidSignature):
            claims(text, label=label)


def test_the_service_accepts_exactly_the_tickets_the_hub_signs() -> None:
    """The two ends share no code, so this holds them together; a difference would only show as reads from GitHub."""
    read = ticket.fetch(SIGNER, "example-org/one", device=DEVICE, operation=OPERATION, now=1000)
    signal = ticket.sync(SIGNER, "example-org/one", now=1000)
    for text, use in ((read, service.FETCH), (signal, service.SYNC)):
        found = service.verify(SIGNER.public_key, text, use=use, repo="example-org/one", now=1000)
        assert found == claims(text)
        assert text == service.sign(SIGNER.sign, found)
    with pytest.raises(service.TicketError, match="ticket_repo"):
        service.verify(SIGNER.public_key, signal, use=service.FETCH, repo="example-org/one", now=1000)


@pytest.mark.parametrize("use", [ticket.SESSION_WRITE, ticket.SESSION_READ])
def test_a_ticket_for_the_git_data_of_a_session_names_its_whole_namespace(use: str) -> None:
    text = ticket.session(
        SIGNER, use, "example-org/one", holder=HOLDER, device=DEVICE, operation=OPERATION, now=1000.9
    )
    found = {"v": 1, "use": use, "repo": "example-org/one", "device": DEVICE, "op": OPERATION, "exp": 1300, **HOLDER}
    assert claims(text) == found
    assert len(text) <= 2048
    assert service.verify(SIGNER.public_key, text, use=use, repo="example-org/one", now=1000) == found
    for other in {service.FETCH, service.SYNC, service.SESSION_WRITE, service.SESSION_READ} - {use}:
        with pytest.raises(service.TicketError, match="ticket_repo"):
            service.verify(SIGNER.public_key, text, use=other, repo="example-org/one", now=1000)
    with pytest.raises(service.TicketError, match="ticket_repo"):
        service.verify(SIGNER.public_key, text, use=use, repo="example-org/two", now=1000)


# -- the answer of a registration -------------------------------------------------------------------------------------


def answer(**changes: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "mirror": MIRROR,
        "facts": grant.GitMirrorFacts(repo="Example-Org/One"),
        "decided": {"state": "accepted"},
        "kind": "platform",
        **changes,
    }
    kind = options.pop("kind")
    return grant.answer(
        options["mirror"],
        SIGNER,
        options["facts"],
        options["decided"],
        device=UUID(DEVICE),
        kind=kind,
        operation=OPERATION,
        now=NOW,
    )


def test_a_covered_repository_of_a_platform_device_gets_a_ticket() -> None:
    found = answer()["git_mirror"]
    assert found["url"] == ORIGIN
    named = claims(found["ticket"])
    assert (named["repo"], named["device"], named["op"]) == ("example-org/one", DEVICE, OPERATION)
    assert named["exp"] == int(NOW.timestamp()) + 300
    assert "git_mirror" in answer(decided={"state": "accepted", "replayed": True})


@pytest.mark.parametrize(
    "changes",
    [
        {"mirror": None},
        {"facts": None},
        {"facts": grant.GitMirrorFacts(repo="example-org/other")},
        {"kind": "org"},
        {"kind": None},
        {"decided": {"state": "rejected", "error_code": "rights_denied"}},
        {"decided": {}},
    ],
)
def test_nothing_is_answered_when_a_condition_is_missing(changes: dict[str, Any]) -> None:
    assert answer(**changes) == {}


def session_answer(**changes: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "mirror": MIRROR,
        "facts": grant.GitMirrorFacts(repo="Example-Org/One"),
        "decided": {"state": "accepted"},
        "kind": "platform",
        "operation_type": "github.commit",
        **changes,
    }
    return grant.session_answer(
        options.pop("mirror"),
        SIGNER,
        options.pop("facts"),
        options.pop("decided"),
        holder=HOLDER,
        device=UUID(DEVICE),
        operation=OPERATION,
        now=NOW,
        **options,
    )


@pytest.mark.parametrize("op_type", sorted(grant.SESSION_USES))
def test_a_session_writes_with_a_commit_or_a_push_and_reads_with_a_read(op_type: str) -> None:
    found = session_answer(operation_type=op_type)["git_session"]
    assert found["url"] == ORIGIN
    named = claims(found["ticket"])
    write = op_type in ("github.commit", "github.push")
    assert named["use"] == ("session.write" if write else "session.read")
    assert {key: named[key] for key in HOLDER} == HOLDER
    assert (named["repo"], named["device"], named["op"]) == ("example-org/one", DEVICE, OPERATION)


@pytest.mark.parametrize(
    "changes",
    [
        {"mirror": None},
        {"facts": None},
        {"facts": grant.GitMirrorFacts(repo="example-org/other")},
        {"kind": "org"},
        {"decided": {"state": "denied", "error_code": "rights_denied"}},
    ],
)
def test_no_ticket_for_git_data_of_a_session_when_a_condition_is_missing(changes: dict[str, Any]) -> None:
    assert session_answer(**changes) == {}


def test_only_a_platform_device_of_a_hub_with_a_mirror_is_told_to_name_repositories() -> None:
    assert grant.published(MIRROR, "platform") is True
    assert grant.published(MIRROR, "org") is False
    assert grant.published(None, "platform") is False
