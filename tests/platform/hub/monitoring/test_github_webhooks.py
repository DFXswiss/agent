"""U-HUB-webhooks: GitHub's webhooks into the hub (ADR-798 addendum 1, ADR-1937 W1; 03-api.md sections 4.17 and 6.1).

A platform operator creates a hook of a GitHub owner and gets its secret once; a delivery of any event signed with it,
of that owner, is stored once completely (headers, body byte for byte), and after the commit the relay puts a routed
event into the feed with its routed fields and hints every platform device; a bad, missing or other hook's signature,
a malformed body, another owner and a replayed delivery ID are refused and counted; only platform devices read the
feed; rotation keeps the old secret a day; retiring ends it; the textfile shows deliveries, refusals and lag. The
deliveries are what the GitHub double sends (`agent_doubles.github.webhooks`)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus, Pull, Repo
from agent_hub.crypto import platformkey
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.deliveryledger import store as ledger_store
from agent_hub.github_budgets import store as budget_store
from agent_hub.http import timing
from agent_hub.http.limits import WEBHOOK_PER_MINUTE
from agent_hub.http.routing import make_spec
from agent_hub.pulls import linked
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from agent_hub.stream import publish
from agent_hub.webhooks import deliveries, relay, routes, sizes, store
from tests.platform.hub.feed_reads import feed_reads
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import audit_rows

PATH = "/v1/github/webhooks"
SHA = "a" * 40
OTHER_SHA = "b" * 40
NO_CONTRACT = {"contract": False}
MIGRATIONS = Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations"
MIGRATION = MIGRATIONS / "20261222203238_github_hook_delivered.sql"
"""The migration that adds and fills `hub.github_hook_delivered`."""


def fill_step_rows() -> int:
    """The rows of `seq` per step of `MIGRATION`'s fill, read from the migration itself (`step constant bigint`)."""
    found = re.search(r"\bstep constant bigint := (\d+);", MIGRATION.read_text())
    assert found is not None
    return int(found.group(1))


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


def repo(owner: str = "DFX-Org", name: str = "Agent") -> Repo:
    found = Repo(owner, name, 7, 70, "Organization", False, "main", None, 0)
    found.refs["refs/heads/feature"] = SHA
    found.pulls[12] = Pull(12, 1200, "t", None, "feature", "main", False, "open", "octocat", 0)
    return found


PLATFORM_KEY = platformkey.derive_platform_key(b"\x09" * 32, 1)
NOTHING: dict[str, object] = {"head_sha": None, "number": None, "repo": None, "state": None}


def certify(watch: Watch) -> None:
    """The hub holds the certificate of epoch 1 of the platform key (only its public `kem`; the root's signature is
    checked where certificates arrive, `platformkey.store`, not here)."""
    kem = b64u_decode(platformkey.platform_kem_public(PLATFORM_KEY), 32)
    watch.desk.execute(
        "INSERT INTO hub.platform_key (epoch, kem, seq, sig, created_at) VALUES (1, %s, 0, %s, now())"
        " ON CONFLICT (epoch) DO NOTHING",
        kem,
        b"\x00" * 64,
    )


def create(user: Actor, owner: str = "DFX-Org", watch: Watch | None = None) -> dict[str, Any]:
    if watch is not None:
        certify(watch)
    response = user.browser.post("/v1/platform/github-hooks", json={"owner": owner})
    assert response.status_code == 200, response.text
    return dict(response.json())


def relayed(watch: Watch) -> int:
    """One pass of the relay `webhooks.relay`, as the job runs it after the request's commit (the test hub runs no
    jobs): the deliveries it handed on."""
    return relay.drain(watch.hub.app.state.hub)


def post(watch: Watch, delivery: gh.Delivery, *, checked: bool = True, **headers: str) -> Any:
    """Post `delivery` as GitHub does; nothing relays it yet."""
    sent = {**delivery.headers, **headers}
    options: dict[str, Any] = {} if checked else {"extensions": NO_CONTRACT}
    return watch.hub.anon.post(PATH, content=delivery.body, headers=sent, **options)


def send(watch: Watch, delivery: gh.Delivery, *, checked: bool = True, **headers: str) -> Any:
    """Post `delivery` as GitHub does and run the relay's pass after the answer, as the job does."""
    answer = post(watch, delivery, checked=checked, **headers)
    relayed(watch)
    return answer


def raw_rows(watch: Watch) -> list[tuple[Any, ...]]:
    """`(seq, delivery_id, event, action, owner, repository, headers, body, size, digest)` of every stored delivery."""
    return [
        tuple(row)
        for row in watch.desk.rows(
            "SELECT seq, delivery_id, event, action, owner, repository, headers, body, size, digest"
            " FROM hub.github_delivery_raw ORDER BY seq"
        )
    ]


def opened(epoch: Any, seq: int, sealed: Any) -> dict[str, object]:
    if sealed is None:
        return NOTHING
    return platformkey.open_github_delivery(PLATFORM_KEY, epoch=int(epoch), seq=seq, sealed=str(sealed))


def stored(watch: Watch) -> list[tuple[Any, ...]]:
    """`(delivery_id, event, action, repo, head_sha, number, state)` of each stored delivery, the routed fields as a
    platform device opens them; the row itself holds none of them in the clear."""
    rows = watch.desk.rows(
        "SELECT seq, delivery_id, event, action, epoch, sealed, row_to_json(d)::text FROM hub.github_delivery d"
        " ORDER BY seq"
    )
    found = []
    for seq, delivery_id, event, action, epoch, sealed, text in rows:
        fields = opened(epoch, int(seq), sealed)
        for value in (fields["repo"], fields["head_sha"]):
            assert value is None or str(value) not in text  # never in the clear
        found.append(
            (delivery_id, event, action, fields["repo"], fields["head_sha"], fields["number"], fields["state"])
        )
    return found


def counts(watch: Watch) -> dict[tuple[str, str], int]:
    rows = watch.desk.rows("SELECT outcome, reason, count FROM hub.github_delivery_count")
    return {(str(outcome), str(reason)): int(count) for outcome, reason, count in rows}


def secret_of(hook: dict[str, Any]) -> bytes:
    """The key GitHub signs with: the secret exactly as the hub answered it and the operator pasted it."""
    return str(hook["secret"]).encode("ascii")


def hints(published: publish.MemoryPublisher) -> list[UUID]:
    return [item.audience.id for item in published.items() if item.frame == "github_events"]


def test_a_signed_delivery_is_stored_once_and_hints_the_platform_devices(
    watch: Watch, published: publish.MemoryPublisher
) -> None:
    operator = admin(watch)
    hook = create(operator, watch=watch)
    assert hook["owner"] == "dfx-org"
    assert hook["url"].endswith(PATH)
    assert hook["content_type"] == "application/json"
    assert set(hook["events"]) == deliveries.EVENTS - {"ping"}
    assert hook["rotated"] == []
    assert audit_rows(watch.desk, "github_hook.create") == [
        ("user", UUID(operator.id), hook["id"], {"owner": "dfx-org", "rotated": 0, "kind": "owner"})
    ]
    platform = watch.world.device("platform")
    run = CheckRun(1, "test", SHA, "completed", "failure")
    delivery = gh.deliver("check_run", gh.check_run(repo(), run, "completed", 1000, [12]), secret_of(hook))
    answer = send(watch, delivery)
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert stored(watch) == [(delivery.delivery_id, "check_run", "completed", "dfx-org/agent", SHA, 12, "failure")]
    assert UUID(platform.id) in hints(published)
    org_devices = watch.desk.rows("SELECT id FROM hub.device WHERE kind <> 'platform'")
    assert not {row[0] for row in org_devices} & set(hints(published))
    # GitHub's redelivery of the same delivery, or an attacker's replay: refused, nothing new is stored or hinted
    published.clear()
    replay = send(watch, delivery, checked=False)
    assert (replay.status_code, replay.json()["error"]) == (409, "id_conflict")
    assert len(stored(watch)) == 1
    assert hints(published) == []
    assert counts(watch) == {("received", "check_run"): 1, ("refused", "replay"): 1}


@pytest.mark.parametrize(
    ("change", "reason", "status", "code"),
    [
        ({"X-Hub-Signature-256": "sha256=" + "0" * 64}, "signature", 401, "signature_invalid"),
        ({"X-Hub-Signature-256": "sha1=abc"}, "signature", 401, "signature_invalid"),
        ({"X-Hub-Signature-256": ""}, "signature", 401, "signature_invalid"),
        ({"X-GitHub-Event": "Check Run"}, "headers", 400, "request_invalid"),
        ({"X-GitHub-Delivery": "x" * 65}, "headers", 400, "request_invalid"),
        ({"Content-Type": "application/x-www-form-urlencoded"}, "headers", 400, "request_invalid"),
    ],
)
def test_a_delivery_that_does_not_verify_is_refused_and_counted(
    watch: Watch, change: dict[str, str], reason: str, status: int, code: str
) -> None:
    hook = create(admin(watch))
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    answer = send(watch, delivery, checked=False, **change)
    assert (answer.status_code, answer.json()["error"]) == (status, code)
    assert stored(watch) == []
    assert counts(watch) == {("refused", reason): 1}


def test_a_missing_header_or_an_unknown_secret_is_refused(watch: Watch) -> None:
    hook = create(admin(watch))
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    for name in ("X-GitHub-Event", "X-GitHub-Delivery"):
        headers = {key: value for key, value in delivery.headers.items() if key != name}
        answer = watch.hub.anon.post(PATH, content=delivery.body, headers=headers, extensions=NO_CONTRACT)
        assert answer.status_code == 400
    headers = {key: value for key, value in delivery.headers.items() if key != "X-Hub-Signature-256"}
    answer = watch.hub.anon.post(PATH, content=delivery.body, headers=headers, extensions=NO_CONTRACT)
    assert answer.status_code == 401
    other = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), b"\x01" * 32)
    assert send(watch, other, checked=False).status_code == 401
    assert counts(watch) == {("refused", "headers"): 2, ("refused", "signature"): 2}


def test_the_pasted_text_verifies_and_the_raw_bytes_do_not(watch: Watch) -> None:
    """GitHub signs with the text pasted into its form, the hex the hub answered once; a signature made with the raw
    bytes behind that hex is not what GitHub sends and is refused (the App webhook got only 401s before)."""
    hook = create(admin(watch))
    payload = gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000)
    raw = gh.deliver("push", payload, bytes.fromhex(hook["secret"]))
    assert send(watch, raw, checked=False).status_code == 401
    pasted = gh.deliver("push", payload, str(hook["secret"]).encode("ascii"))
    assert send(watch, pasted).status_code == 200


def test_without_a_hook_nothing_verifies(watch: Watch) -> None:
    delivery = gh.deliver("ping", gh.ping("dfx-org", 70), b"\x02" * 32)
    assert send(watch, delivery, checked=False).status_code == 401


def test_a_body_that_is_no_object_is_refused(watch: Watch) -> None:
    hook = create(admin(watch))
    for body in (b"[1]", b"{nope"):
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": f"d-{len(body)}",
            "X-Hub-Signature-256": gh.signature(secret_of(hook), body),
        }
        answer = watch.hub.anon.post(PATH, content=body, headers=headers, extensions=NO_CONTRACT)
        assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert counts(watch) == {("refused", "body"): 2}


def test_a_hook_speaks_only_for_its_own_owner(watch: Watch) -> None:
    """Whoever holds one owner's secret cannot announce events of another owner's repositories."""
    hook = create(admin(watch), "dfx-org")
    foreign = gh.deliver("push", gh.push(repo("someone-else"), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    answer = send(watch, foreign, checked=False)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert stored(watch) == []
    assert counts(watch) == {("refused", "owner"): 1}
    # Review 1: the owner login names the hook's owner, the full name (what the delivery is stored by) another one
    forged = gh.push(repo("victim-org"), "refs/heads/main", "0" * 40, SHA, 1000)
    forged["repository"]["owner"]["login"] = "dfx-org"
    answer = send(watch, gh.deliver("push", forged, secret_of(hook)), checked=False)
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert stored(watch) == []
    assert counts(watch) == {("refused", "owner"): 1, ("refused", "owner_unread"): 1}


def no_login(found: dict[str, Any]) -> None:
    del found["owner"]["login"]


def another_login(found: dict[str, Any]) -> None:
    found["owner"]["login"] = "someone-else"


def no_owner(found: dict[str, Any]) -> None:
    found["owner"] = None


def no_slash(found: dict[str, Any]) -> None:
    found["full_name"] = "no slash"


@pytest.mark.parametrize("spoil", [no_login, another_login, no_owner, no_slash])
def test_a_malformed_delivery_of_the_hook_s_own_repository_is_no_other_owner_s(
    watch: Watch, spoil: Callable[[dict[str, Any]], None]
) -> None:
    """Review 2 of #3406: a review of the own repository whose owner cannot be read is refused as malformed, so the
    ledger keeps it as `request`, which every reader counts as lost, and never as `owner`."""
    hook = create(admin(watch), "dfx-org")
    review = {
        "action": "submitted",
        "review": {"id": 1, "state": "changes_requested"},
        "pull_request": {"number": 7},
        "repository": gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000)["repository"],
        "sender": {"login": "dfx-org", "id": 5},
    }
    spoil(review["repository"])
    answer = send(watch, gh.deliver("pull_request_review", review, secret_of(hook)), checked=False)
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert ledger_store.reason_of(answer.status_code) == "request"
    assert stored(watch) == []
    assert counts(watch) == {("refused", "owner_unread"): 1}


APP_ID = 6080269
"""The App of the `app` hooks below (the one App of the Agent, ADR-1759)."""
APP_ACCOUNT = "dfx-app-account"
"""The account an `app` hook names as its owner: the account the App belongs to, no owner it is checked against."""
BOUND = 4242
"""An installation of `APP_ID` an organization of the platform has bound."""


def create_app(user: Actor, app_id: int = APP_ID) -> dict[str, Any]:
    response = user.browser.post(
        "/v1/platform/github-hooks", json={"owner": APP_ACCOUNT, "kind": "app", "app_id": app_id}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def bind(
    watch: Watch, installation: int, *, app_id: int = APP_ID, kind: str = "github", owner_kind: str = "org"
) -> UUID:
    """An organization of the platform holds a company GitHub record with the App and has chosen `installation` on it
    (`hub.github_app`, as `PUT /v1/github-identities/{id}/installation` stores it); the organization's ID. `kind` and
    `owner_kind` make the record one that is no organization's company GitHub record, though it names the
    organization's ID as its owner."""
    org = UUID(str(watch.desk.rows("SELECT id FROM hub.org WHERE NOT private ORDER BY id LIMIT 1")[0][0]))
    record = UUID(uuid7())
    watch.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, now(), %s, now(), false)",
        record,
        org,
        kind,
        b"\x00" * 28,
        b"\x00" * 64,
        owner_kind,
    )
    watch.desk.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)"
        " VALUES (%s, %s, 'dfx-agent', %s, now(), %s, %s)",
        record,
        app_id,
        UUID(uuid7()),
        installation,
        installation + 1,
    )
    return org


def of_installation(payload: dict[str, Any], installation: int | None) -> dict[str, Any]:
    """`payload` as GitHub sends it to an App's webhook: with the installation it is for."""
    if installation is not None:
        payload["installation"] = {"id": installation, "node_id": "x"}
    return payload


def app_push(owner: str, installation: int | None) -> dict[str, Any]:
    return of_installation(gh.push(repo(owner), "refs/heads/main", "0" * 40, SHA, 1000), installation)


def test_an_app_hook_stores_a_delivery_for_an_owner_without_an_own_hook(watch: Watch) -> None:
    """ADR-2032 S2, ADR-1937 section 4.3: a delivery of the App's webhook for an installation an organization of the
    platform has bound is stored, also for an owner that has no hook of its own - before, every such delivery was
    refused with the reason `owner`. One of an installation nobody bound, without an installation or of another App's
    installation stays refused, counted with the reason of its own, `installation`."""
    operator = admin(watch)
    hook = create_app(operator)
    assert (hook["owner"], hook["kind"], hook["app_id"]) == (APP_ACCOUNT, "app", APP_ID)
    assert audit_rows(watch.desk, "github_hook.create")[-1][3] == {
        "owner": APP_ACCOUNT,
        "rotated": 0,
        "kind": "app",
        "app_id": APP_ID,
    }
    bind(watch, BOUND)
    bind(watch, 777, app_id=APP_ID + 1)  # another App's installation
    accepted = gh.deliver("push", app_push("Unhooked-Org", BOUND), secret_of(hook))
    answer = send(watch, accepted)
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    rows = watch.desk.rows("SELECT hook_id, owner, repository FROM hub.github_delivery_raw")
    assert [tuple(row) for row in rows] == [(UUID(hook["id"]), "unhooked-org", "unhooked-org/agent")]
    for installation in (999, None, 777):
        refused = gh.deliver("push", app_push("Unhooked-Org", installation), secret_of(hook))
        answer = send(watch, refused, checked=False)
        assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    # an installation of the App's webhook is never one the hook's own account names: a delivery for that account
    # without a bound installation is refused as well
    unnamed = gh.deliver("push", app_push(APP_ACCOUNT, None), secret_of(hook))
    assert send(watch, unnamed, checked=False).status_code == 403
    assert counts(watch) == {
        ("received", "push"): 1,
        ("refused", "installation"): 4,
        ("handoff_skipped", "app_hook"): 1,
    }
    # the operator's list names the hook's kind and App beside its kept deliveries
    listed = operator.browser.get("/v1/platform/github-hooks").json()["hooks"]
    assert [(item["id"], item["kind"], item["app_id"], item["deliveries"]) for item in listed] == [
        (hook["id"], "app", APP_ID, 1)
    ]


def app_ping(app_id: int) -> dict[str, Any]:
    """The `ping` GitHub sends when an App's webhook is set: it names the App (`hook.app_id`), no installation, no
    repository, no organization."""
    return {
        "zen": "Keep it logically awesome.",
        "hook_id": 1,
        "hook": {"type": "App", "id": 1, "app_id": app_id, "active": True, "events": ["push"]},
    }


def test_the_app_webhook_s_own_ping_is_stored_for_the_app_it_names(watch: Watch) -> None:
    """Review 1 of #2092, finding 5: the App webhook's `ping` names no installation; it is accepted through the `app`
    hook when the App it names is the hook's, stored as the App's account's, and a ping that names another App is
    refused: counted `installation` when it names an owner, else malformed."""
    hook = create_app(admin(watch))
    assert deliveries.owner_of(app_ping(APP_ID), "ping") is None
    answer = send(watch, gh.deliver("ping", app_ping(APP_ID), secret_of(hook)))
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert [row[2:6] for row in raw_rows(watch)] == [("ping", None, APP_ACCOUNT, None)]
    # Review 2 of #2092: the ping's row is the App's account's also when the ping names a sender
    with_sender = {**app_ping(APP_ID), "sender": {"login": "some-user", "id": 5}}
    assert deliveries.owner_of(with_sender, "ping") == "some-user"
    assert send(watch, gh.deliver("ping", with_sender, secret_of(hook))).status_code == 200
    assert [row[4] for row in raw_rows(watch)] == [APP_ACCOUNT, APP_ACCOUNT]
    foreign = {**app_ping(APP_ID + 1), "sender": {"login": "some-user", "id": 5}}
    other = send(watch, gh.deliver("ping", foreign, secret_of(hook)), checked=False)
    assert (other.status_code, other.json()["error"]) == (403, "forbidden")
    nameless = send(watch, gh.deliver("ping", {"zen": "z", "hook": {"type": "App"}}, secret_of(hook)), checked=False)
    assert nameless.status_code == 400
    # Review 2 of #2092: only a `ping` takes the App's ping path - a push that names the hook's App and no installation
    # is refused `installation`
    pushed = {**app_push("o1", None), "hook": {"app_id": APP_ID}}
    answer = send(watch, gh.deliver("push", pushed, secret_of(hook)), checked=False)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert counts(watch) == {
        ("received", "ping"): 2,
        ("refused", "installation"): 2,
        ("refused", "owner_unread"): 1,
        ("handoff_skipped", "app_hook"): 2,
    }


def installation_event(event: str, installation: int, login: str | None, *, top_level: bool = False) -> dict[str, Any]:
    """An App's event about an installation itself: no repository, no organization, the person who acted as sender."""
    account = {} if login is None else {"account": {"login": login, "id": 9}}
    payload: dict[str, Any] = {"action": "created", "installation": {"id": installation}, "sender": {"login": "a-user"}}
    if top_level:
        payload.update(account)
    else:
        payload["installation"].update(account)
    return payload


def test_an_app_hook_s_delivery_is_stored_only_with_the_owner_it_names(watch: Watch) -> None:
    """Review 1 of #2092, finding 6: through an `app` hook a delivery that names no owner is refused as malformed, also
    for a bound installation; the installation events speak for their installation's account, never for their sender."""
    hook = create_app(admin(watch))
    bind(watch, BOUND)
    for event, top_level in (("installation", False), ("installation_repositories", False)):
        payload = installation_event(event, BOUND, "Unhooked-Org", top_level=top_level)
        assert send(watch, gh.deliver(event, payload, secret_of(hook))).status_code == 200
    target = installation_event("installation_target", BOUND, "Renamed-Org", top_level=True)
    target["action"] = "renamed"
    assert send(watch, gh.deliver("installation_target", target, secret_of(hook))).status_code == 200
    assert [row[2:6] for row in raw_rows(watch)] == [
        ("installation", "created", "unhooked-org", None),
        ("installation_repositories", "created", "unhooked-org", None),
        ("installation_target", "renamed", "renamed-org", None),
    ]
    accountless = gh.deliver("installation", installation_event("installation", BOUND, None), secret_of(hook))
    forged = app_push("victim-org", BOUND)
    forged["repository"]["owner"]["login"] = "other-org"
    for delivery in (accountless, gh.deliver("push", forged, secret_of(hook))):
        answer = send(watch, delivery, checked=False)
        assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert counts(watch)[("refused", "owner_unread")] == 2
    # an `owner` hook reads an installation event as before: its sender's login
    assert deliveries.owner_of(installation_event("installation", BOUND, "Unhooked-Org")) == "a-user"
    # Review 2 of #2092: the installation's own account comes before a top-level account
    both = installation_event("installation", BOUND, "Installed-Org")
    both["account"] = {"login": "Other-Org", "id": 10}
    assert deliveries.installation_account(both) == "installed-org"


def test_a_change_of_an_installation_has_the_hub_ask_github_at_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5300: the delivery that says an organization accepted further permissions, or chose other
    repositories, wakes the job that keeps them, also through an `app` hook whose deliveries nobody else is handed. Red
    before: the answer came with the ask of every 300 seconds."""
    woken: list[str] = []
    monkeypatch.setattr(linked, "wake_job", lambda job, _after: woken.append(job))
    linked.TOLD.take()
    monkeypatch.setattr(linked, "SPACING", linked.Spacing())
    monkeypatch.setattr(relay, "SEEN", relay._Seen())
    secret = secret_of(create_app(admin(watch)))
    bind(watch, BOUND)
    assert post(watch, gh.deliver("push", app_push("DFX-Org", BOUND), secret)).status_code == 200
    assert (relayed(watch), woken, linked.TOLD.take()) == (1, [], None)
    accepted = installation_event("installation", BOUND, "DFX-Org")
    accepted["action"] = "new_permissions_accepted"
    assert post(watch, gh.deliver("installation", accepted, secret)).status_code == 200
    assert (relayed(watch), woken) == (1, ["pulls.linked"])
    assert linked.TOLD.take() == (("right", "gained", "dfx-org"),)
    renamed = {**app_push("DFX-Org", BOUND), "action": "renamed"}
    renamed["changes"] = {"repository": {"name": {"from": "before"}}}
    assert post(watch, gh.deliver("repository", renamed, secret)).status_code == 200
    assert (relayed(watch), woken) == (1, ["pulls.linked"] * 2)
    now = renamed["repository"]["full_name"].lower()
    told = (("name", "lost", "dfx-org/before"), ("name", "gained", now))
    assert linked.TOLD.take() == told
    assert post(watch, gh.deliver("repository", {**renamed, "action": "edited"}, secret)).status_code == 200
    assert (relayed(watch), woken, linked.TOLD.take()) == (1, ["pulls.linked"] * 2, None)


def test_repository_deliveries_of_an_app_hook_ask_github_first_at_once_then_spaced(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviews 1 of #5708: whoever bound an installation decides how often its repositories are renamed, so the asks for
    them are bounded; yet a single rename does not wait. One of an `owner` hook always asks at once."""
    woken: list[float] = []
    now = [1000.0]
    monkeypatch.setattr(linked, "wake_job", lambda _job, after: woken.append(after))
    monkeypatch.setattr(linked, "_monotonic", lambda: now[0])
    monkeypatch.setattr(linked, "SPACING", linked.Spacing())
    monkeypatch.setattr(relay, "SEEN", relay._Seen())
    linked.TOLD.take()
    secret = secret_of(create_app(admin(watch)))
    bind(watch, BOUND)
    renamed = {**app_push("DFX-Org", BOUND), "action": "renamed"}
    renamed["changes"] = {"repository": {"name": {"from": "before"}}}

    def renames(seconds: float) -> list[float]:
        """One more rename so many seconds after the first one: the waits of all passes begun until then."""
        now[0] = 1000.0 + seconds
        assert post(watch, gh.deliver("repository", renamed, secret)).status_code == 200
        assert relayed(watch) == 1
        return list(woken)

    assert renames(0) == [0.0]
    assert renames(10) == [0.0, 50.0]  # 60 s after the first one
    assert renames(30) == [0.0, 50.0]  # shares that pass
    assert len(linked.TOLD.take() or ()) == 6  # and nothing of what the three told is lost
    assert renames(70) == [0.0, 50.0, 50.0]  # 60 s after the second pass
    assert renames(500) == [0.0, 50.0, 50.0, 0.0]  # a single one again
    with monkeypatch.context() as owner:
        owner.setattr(relay, "trusted", lambda _stored: True)  # as one of an `owner` hook
        assert renames(501) == [0.0, 50.0, 50.0, 0.0, 0.0]
    assert renames(502) == [0.0, 50.0, 50.0, 0.0, 0.0, 58.0]
    linked.TOLD.take()


def test_another_process_spaces_its_asks_for_the_same_deliveries(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5708: a second process of the hub only finds that the first one relayed a delivery. For repository
    deliveries of an `app` hook it asks as seldom as the first one, and at once again when one about an installation
    was among them, whichever came last. Red before: it asked at once for every one it found."""
    woken: list[float] = []
    now = [1000.0]
    monkeypatch.setattr(linked, "wake_job", lambda _job, after: woken.append(after))
    monkeypatch.setattr(linked, "_monotonic", lambda: now[0])
    first, second = ((relay._Seen(), linked.Spacing()) for _ in range(2))
    secret = secret_of(create_app(admin(watch)))
    bind(watch, BOUND)
    renamed = {**app_push("DFX-Org", BOUND), "action": "renamed"}
    accepted = {**installation_event("installation", BOUND, "DFX-Org"), "action": "new_permissions_accepted"}

    def passed(process: tuple[relay._Seen, linked.Spacing]) -> int:
        monkeypatch.setattr(relay, "SEEN", process[0])
        monkeypatch.setattr(linked, "SPACING", process[1])
        return relayed(watch)

    def found(seconds: float, *events: tuple[str, dict[str, Any]]) -> list[float]:
        """The first process relays `events`; the waits of the passes the second one begins for them."""
        now[0] = 1000.0 + seconds
        for event, payload in events:
            assert post(watch, gh.deliver(event, payload, secret)).status_code == 200
        assert passed(first) == len(events)
        woken.clear()
        linked.TOLD.take()
        assert passed(second) == 0
        assert linked.TOLD.take() == ((linked.UNSAID,) if events else None)
        return list(woken)

    repository = ("repository", renamed)
    assert found(0) == []
    assert found(0, repository) == [0.0]
    assert found(10, repository, repository) == [50.0]
    assert found(20, repository) == []  # shares that pass
    assert found(30, ("installation", accepted), repository) == [0.0]
    assert found(40, repository) == []
    # where the deliveries in between cannot be read, it asks at once and the pass goes on (Review 1 of #5708)
    failing = "agent_hub.webhooks.store.only_spaced"
    monkeypatch.setattr(failing, lambda *_: (_ for _ in ()).throw(RuntimeError("no database")))
    assert found(50, repository) == [0.0]


@pytest.mark.parametrize("more", [False, True], ids=["nothing waits", "another delivery waits"])
def test_a_change_of_an_installation_outlives_the_process_that_relayed_it(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, *, more: bool
) -> None:
    """Review 2 of #5698: the process that relayed the delivery stops right after its commit, or is the old one of a
    rollout. The next pass of another process asks GitHub, once. Red before: only the relaying process knew of it."""
    secret = secret_of(create_app(admin(watch)))
    bind(watch, BOUND)
    accepted = installation_event("installation", BOUND, "DFX-Org")
    assert post(watch, gh.deliver("installation", accepted, secret)).status_code == 200
    with monkeypatch.context() as stopped:
        stopped.setattr(linked, "installation_told", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("stopped")))
        with pytest.raises(RuntimeError, match="stopped"):
            relayed(watch)
    monkeypatch.setattr(relay, "SEEN", relay._Seen())  # the memory of another process
    linked.TOLD.take()
    if more:
        assert post(watch, gh.deliver("push", app_push("DFX-Org", BOUND), secret)).status_code == 200
    assert (relayed(watch), linked.TOLD.take()) == (int(more), (linked.UNSAID,))
    assert (relayed(watch), linked.TOLD.take()) == (0, None)


NEW = {"full_name": "DFX-Org/New"}


@pytest.mark.parametrize(
    ("event", "payload", "tells"),
    [
        ("installation", {"action": "new_permissions_accepted"}, (("right", "gained", "dfx-org"),)),
        ("installation", {"action": "suspend"}, (("right", "lost", "dfx-org"), ("name", "lost", "dfx-org"))),
        ("installation", {"action": "deleted"}, (("right", "lost", "dfx-org"), ("name", "lost", "dfx-org"))),
        ("installation", {"action": "created"}, (("right", "gained", "dfx-org"), ("name", "gained", "dfx-org"))),
        ("installation", {"action": "unsuspend"}, (("right", "gained", "dfx-org"), ("name", "gained", "dfx-org"))),
        ("installation", {"action": "of_tomorrow"}, ()),
        ("installation", {"action": ["created"]}, ()),
        (
            "installation_target",
            {"action": "renamed", "changes": {"login": {"from": "Old-Org"}}},
            (("name", "lost", "old-org"), ("name", "gained", "dfx-org")),
        ),
        ("installation_target", {"action": "renamed", "changes": ["login"]}, (("name", "gained", "dfx-org"),)),
        (
            "installation_repositories",
            {
                "action": "added",
                "repositories_added": [{"full_name": "DFX-Org/One"}, {"full_name": 1}, "two"],
                "repositories_removed": [{"full_name": "DFX-Org/Gone"}],
            },
            (("name", "gained", "dfx-org/one"),),
        ),
        (
            "installation_repositories",
            {"action": "removed", "repositories_added": [], "repositories_removed": [{"full_name": "DFX-Org/Gone"}]},
            (("name", "lost", "dfx-org/gone"),),
        ),
        (
            "installation_repositories",
            {"action": "of_tomorrow", "repositories_added": [{"full_name": "DFX-Org/One"}]},
            (),
        ),
        ("installation_repositories", {"repositories_removed": [{"full_name": "DFX-Org/Gone"}]}, ()),
        ("installation_target", {"action": "of_tomorrow", "changes": {"login": {"from": "Old-Org"}}}, ()),
        ("installation_repositories", {"action": "added", "repositories_added": None}, ()),
        ("repository", {"action": "created", "repository": NEW}, (("name", "gained", "dfx-org/new"),)),
        ("repository", {"action": "deleted", "repository": NEW}, (("name", "lost", "dfx-org/new"),)),
        (
            "repository",
            {"action": "renamed", "repository": NEW, "changes": {"repository": {"name": {"from": "Old"}}}},
            (("name", "lost", "dfx-org/old"), ("name", "gained", "dfx-org/new")),
        ),
        ("repository", {"action": "renamed", "repository": NEW}, (("name", "gained", "dfx-org/new"),)),
        (
            "repository",
            {"action": "transferred", "repository": NEW, "changes": {"owner": {"from": {"user": {"login": "Ann"}}}}},
            (("name", "lost", "ann/new"), ("name", "gained", "dfx-org/new")),
        ),
        (
            "repository",
            {
                "action": "transferred",
                "repository": NEW,
                "changes": {"owner": {"from": {"organization": {"login": "Old-Org"}}}},
            },
            (("name", "lost", "old-org/new"), ("name", "gained", "dfx-org/new")),
        ),
        ("repository", {"action": "archived", "repository": NEW}, ()),
        ("repository", {"action": "deleted"}, ()),
    ],
)
def test_an_installation_delivery_tells_only_of_what_it_names(
    event: str, payload: dict[str, Any], tells: tuple[linked.Change, ...]
) -> None:
    """Review 2 of #5535 and of #5698: a change the timed ask finds is told only by a delivery that names it and its
    way, and an action the hub does not know tells of nothing."""
    installation = {"installation": {"id": BOUND, "account": {"login": "DFX-Org"}}}
    assert deliveries.installation_tells(event, {**payload, **installation}) == tells


@pytest.mark.parametrize("value", [2**63, True, 0, -1, "4242", None])
def test_an_installation_or_app_id_is_a_positive_bigint(value: object) -> None:
    """Review 2 of #2092: the IDs an `app` hook's check reads (`deliveries.installation_of`, `ping_app_of`) are positive
    PostgreSQL `bigint` integers (`MAX_BIGINT`); anything else names none."""
    assert deliveries.installation_of({"installation": {"id": value}}) is None
    assert deliveries.ping_app_of({"hook": {"app_id": value}}) is None
    largest = deliveries.MAX_BIGINT
    assert (largest, deliveries.installation_of({"installation": {"id": largest}})) == (2**63 - 1, largest)
    assert deliveries.ping_app_of({"hook": {"app_id": largest}}) == largest


def test_an_installation_beyond_bigint_is_refused_as_none(watch: Watch) -> None:
    """Review 2 of #2092: an installation ID PostgreSQL cannot hold is no installation: `403`, counted `installation`,
    never a lookup that fails."""
    hook = create_app(admin(watch))
    bind(watch, BOUND)
    answer = send(watch, gh.deliver("push", app_push("o1", 2**63), secret_of(hook)), checked=False)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert counts(watch) == {("refused", "installation"): 1}


def test_only_an_app_hook_s_delivery_is_stored_under_the_lock_its_check_took(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2092: `store.BOUND_LOCK` takes the order's lock for an `app` hook's delivery, so only that one is
    stored with `locked=True`; an `owner` hook's delivery takes `store.RAW_LOCK` itself (`locked=False`)."""
    operator = admin(watch)
    owner_hook = create(operator, "dfx-org")
    app_hook = create_app(operator)
    bind(watch, BOUND)
    seen: list[bool] = []
    real = store.store_received

    def recording(connection: Any, raw: store.Raw, now: Any, *, locked: bool = False) -> int | None:
        seen.append(locked)
        return real(connection, raw, now, locked=locked)

    monkeypatch.setattr(store, "store_received", recording)
    assert send(watch, gh.deliver("push", app_push("dfx-org", None), secret_of(owner_hook))).status_code == 200
    assert send(watch, gh.deliver("push", app_push("o1", BOUND), secret_of(app_hook))).status_code == 200
    assert seen == [False, True]


DELIVERY_STATEMENTS = 8
"""The statements of one accepted delivery of an `owner` hook at most, from the hub's own figures (ADR-1191, #2510):
the active secrets alone (no transaction), the store transaction's `BEGIN`, `store.RAW_LOCK`, `store.STORE_RECEIVED` and
`COMMIT`, and the write log of the request. Before #2510: the secrets in a transaction of their own and the count in a
statement of its own."""


def test_an_accepted_delivery_runs_few_statements(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191 (#2510): an accepted delivery verifies in one worker step - the active secrets in one statement on their
    own, the HMACs, the parse - and stores and counts itself in one statement under the order's lock; the statements of
    each delivery are counted under the route's owner from the hub's own figures (`agent_hub.http.timing.TIMINGS`)."""
    hook = create(admin(watch))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    calls = 20
    for index in range(calls):
        delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000 + index), secret_of(hook))
        assert post(watch, delivery).status_code == 200
    mine = [item for item in figures_now.snapshot().statements if PATH in item.owner]
    for item in mine:
        print("  ", item.count, round(item.largest * 1000, 1), item.shape.text[:100])
    per_call = sum(item.count for item in mine) / calls
    print("statements per delivery", per_call)
    assert counts(watch) == {("received", "push"): calls}
    assert per_call <= DELIVERY_STATEMENTS, per_call


def test_a_stored_delivery_of_an_unknown_hook_is_relayed_as_an_owner_hook_s(watch: Watch) -> None:
    """Review 2 of #2092: `hook_id` has no foreign key, so `store.NEXT_RAW` reads the kind of a hook the hub does not
    know as `owner`, as every row was relayed before the kinds."""
    body = b"{}"
    raw = store.Raw("unknown-1", UUID(uuid7()), "ping", None, None, None, {}, body, store.body_digest(body))
    with watch.hub.pool.connection() as connection, connection.transaction():
        store.store_raw(connection, raw, watch.now())
        position, installation, found = store.next_step(connection)
    assert found is not None
    assert (position, installation, found.delivery_id, found.kind) == (0, 0, "unknown-1", store.OWNER)


@pytest.mark.parametrize(("kind", "owner_kind"), [("github", "user"), ("claude_subscription", "org")])
def test_only_an_organization_s_company_github_record_binds_an_installation(
    watch: Watch, kind: str, owner_kind: str
) -> None:
    """Review 1 of #2092, finding 10: a binding on a record that is no organization's company GitHub record - a user's
    GitHub record, or an organization's credential of another kind (Review 2: so `c.kind = 'github'` is pinned) -
    binds nothing."""
    hook = create_app(admin(watch))
    bind(watch, BOUND, kind=kind, owner_kind=owner_kind)
    answer = send(watch, gh.deliver("push", app_push("o1", BOUND), secret_of(hook)), checked=False)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert counts(watch) == {("refused", "installation"): 1}


def test_an_owner_hook_still_speaks_only_for_its_own_owner_beside_an_app_hook(watch: Watch) -> None:
    """A delivery signed with an `owner` hook for another owner stays refused, also when it names an installation the
    platform has bound: an `owner` hook never rides on the App's installations, and the `app` hook's secret is a
    different one."""
    operator = admin(watch)
    owner_hook = create(operator, "dfx-org")
    create_app(operator)
    bind(watch, BOUND)
    foreign = gh.deliver("push", app_push("victim-org", BOUND), secret_of(owner_hook))
    answer = send(watch, foreign, checked=False)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    own = gh.deliver("push", app_push("dfx-org", None), secret_of(owner_hook))
    assert send(watch, own).status_code == 200
    assert counts(watch) == {("received", "push"): 1, ("refused", "owner"): 1}
    kinds = watch.desk.rows("SELECT kind, app_id FROM hub.github_hook ORDER BY kind")
    assert [tuple(row) for row in kinds] == [("app", APP_ID), ("owner", None)]
    # the operator's list: an `owner` hook names no App
    listed = {item["id"]: item for item in operator.browser.get("/v1/platform/github-hooks").json()["hooks"]}
    assert (listed[owner_hook["id"]]["kind"], "app_id" in listed[owner_hook["id"]]) == ("owner", False)


def test_an_app_hook_s_installation_counts_only_while_a_public_organization_binds_it(watch: Watch) -> None:
    """The installations come from the organizations' bindings as the App's provider reads them
    (`agent_hub.dfx_app.binding`): one bound only by a private organization, or no longer bound, is no installation the
    hook speaks for."""
    hook = create_app(admin(watch))
    org = bind(watch, BOUND)
    watch.desk.execute("UPDATE hub.org SET private = true WHERE id = %s", org)
    assert send(watch, gh.deliver("push", app_push("o1", BOUND), secret_of(hook)), checked=False).status_code == 403
    watch.desk.execute("UPDATE hub.org SET private = false WHERE id = %s", org)
    assert send(watch, gh.deliver("push", app_push("o1", BOUND), secret_of(hook))).status_code == 200
    watch.desk.execute("UPDATE hub.github_app SET installation_id = NULL, account_id = NULL")
    assert send(watch, gh.deliver("push", app_push("o2", BOUND), secret_of(hook)), checked=False).status_code == 403


def test_without_the_switch_every_hook_is_checked_against_its_owner(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`github_hook_kinds` off: an `app` hook cannot be created, and one stored while it was on is checked as an
    `owner` hook - a delivery for its own account is stored, one for a bound installation of another owner refused."""
    operator = admin(watch)
    hook = create_app(operator)
    bind(watch, BOUND)
    monkeypatch.setattr(routes, "GITHUB_HOOK_KINDS", "no_such_feature")  # an unknown feature is off
    refused = operator.browser.post(
        "/v1/platform/github-hooks", json={"owner": APP_ACCOUNT, "kind": "app", "app_id": APP_ID}
    )
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    foreign = gh.deliver("push", app_push("unhooked-org", BOUND), secret_of(hook))
    assert send(watch, foreign, checked=False).status_code == 403
    own = gh.deliver("push", app_push(APP_ACCOUNT, BOUND), secret_of(hook))
    assert send(watch, own).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"owner": "x", "kind": "app"},
        {"owner": "x", "app_id": APP_ID},
        {"owner": "x", "kind": "owner", "app_id": APP_ID},
        {"owner": "x", "kind": "app", "app_id": 0},
        {"owner": "x", "kind": "other"},
    ],
)
def test_an_app_hook_names_its_app_and_an_owner_hook_none(watch: Watch, body: dict[str, Any]) -> None:
    answer = admin(watch).browser.post("/v1/platform/github-hooks", json=body, extensions=NO_CONTRACT)
    assert answer.status_code in (400, 422)
    assert answer.json()["error"] == "request_invalid"


@pytest.mark.parametrize("kinds", [True, False])
def test_a_forged_delivery_is_refused_without_its_body_being_parsed(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, kinds: bool
) -> None:
    """Review 1 of #2092 (second pass), fix 1: the body is parsed only after its signature verified, with the switch on
    and off - a forged delivery, here a body that is no JSON with a wrong signature, costs its HMACs and is `401`; the
    route never parses it. A signed one is parsed once."""
    hook = create_app(admin(watch))
    if not kinds:
        monkeypatch.setattr(routes, "GITHUB_HOOK_KINDS", "no_such_feature")
    parsed: list[bytes] = []
    real = routes._parse

    def counting(body: bytes) -> tuple[object, bytes]:
        parsed.append(body)
        return real(body)

    monkeypatch.setattr(routes, "_parse", counting)
    forged = b"{not json" + b"x" * 1024
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "push",
        "X-GitHub-Delivery": "forged-1",
        "X-Hub-Signature-256": gh.signature(b"0" * 64, forged),
    }
    answer = watch.hub.anon.post(PATH, content=forged, headers=headers, extensions=NO_CONTRACT)
    assert (answer.status_code, answer.json()["error"]) == (401, "signature_invalid")
    assert parsed == []
    signed = gh.deliver("ping", app_ping(APP_ID), secret_of(hook))
    assert post(watch, signed, checked=False).status_code in (200, 400)
    assert parsed == [signed.body]


def test_an_app_id_is_a_safe_integer(watch: Watch) -> None:
    """Review 1 of #2092 (second pass), fix 2: `app_id` reaches the audit chain and the answers, which take only safe
    integers: 2^53 is refused `400` before anything is written, 2^53-1 is created and audited."""
    operator = admin(watch)
    too_large = operator.browser.post(
        "/v1/platform/github-hooks",
        json={"owner": APP_ACCOUNT, "kind": "app", "app_id": 2**53},
        extensions=NO_CONTRACT,
    )
    assert too_large.status_code in (400, 422)
    assert too_large.json()["error"] == "request_invalid"
    assert audit_rows(watch.desk, "github_hook.create") == []
    largest = create_app(operator, 2**53 - 1)
    assert largest["app_id"] == 2**53 - 1
    assert audit_rows(watch.desk, "github_hook.create")[-1][3] == {
        "owner": APP_ACCOUNT,
        "rotated": 0,
        "kind": "app",
        "app_id": 2**53 - 1,
    }


def test_a_new_hook_rotates_only_hooks_of_its_own_kind(watch: Watch) -> None:
    """A new `owner` hook rotates the older ones of its owner, a new `app` hook those of its App: never one of the
    other kind, also when the `app` hook names the owner's login as the App's account."""
    operator = admin(watch)
    owner_hook = create(operator, APP_ACCOUNT)
    first_app = create_app(operator)
    assert first_app["rotated"] == []
    second_app = create_app(operator)
    assert second_app["rotated"] == [first_app["id"]]
    other_app = create_app(operator, APP_ID + 1)
    assert other_app["rotated"] == []
    again = create(operator, APP_ACCOUNT)
    assert again["rotated"] == [owner_hook["id"]]


def test_the_feed_and_the_budgets_name_no_app_hook_s_account(watch: Watch) -> None:
    """The feed's hooks and the budgets' hooked owners are those of `owner` hooks: an `app` hook names the account its
    App belongs to, no owner whose webhook is live."""
    operator = admin(watch)
    create(operator, "dfx-org")
    create_app(operator)
    with watch.hub.pool.connection() as connection:
        listed = store.feed(connection, None, watch.hub.clock())["hooks"]
        hooked = {row[0] for row in connection.execute(budget_store.ACTIVE_HOOKS, (watch.hub.clock(),)).fetchall()}
    assert [item["owner"] for item in listed] == ["dfx-org"]
    assert hooked == {"dfx-org"}
    # Review 1 of #2092, finding 9: the budgets' silent owners - an executor's word on open pull requests of the App's
    # account while only the `app` hook names it is no hooked owner
    device = watch.desk.rows("SELECT id FROM hub.device ORDER BY id LIMIT 1")[0][0]
    for owner in ("dfx-org", APP_ACCOUNT):
        watch.desk.execute(
            "INSERT INTO hub.github_owner_word (device_id, owner, open_changes, received_at) VALUES (%s, %s, 3, %s)",
            device,
            owner,
            watch.hub.clock(),
        )
    with watch.hub.pool.connection() as connection:
        silent = budget_store.owners(connection, watch.hub.clock())
    assert [row[0] for row in silent] == ["dfx-org"]


def test_a_user_account_s_hook_takes_its_own_repositories(watch: Watch) -> None:
    hook = create(admin(watch), "some-user", watch)
    found = Repo("some-user", "tools", 8, 80, "User", False, "main", None, 0)
    payload = gh.push(found, "refs/heads/main", "0" * 40, SHA, 1000)
    assert "organization" not in payload
    assert send(watch, gh.deliver("push", payload, secret_of(hook))).status_code == 200
    assert [row[1:4] for row in stored(watch)] == [("push", None, "some-user/tools")]


def test_without_a_certified_platform_key_nothing_routed_is_kept(watch: Watch) -> None:
    """The hub seals the routed fields for the platform key; before its first epoch is certified it keeps none."""
    hook = create(admin(watch))
    payload = gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000)
    assert send(watch, gh.deliver("push", payload, secret_of(hook))).status_code == 200
    assert watch.desk.rows("SELECT event, epoch, sealed FROM hub.github_delivery") == [("push", None, None)]
    assert [row[1:] for row in stored(watch)] == [("push", None, None, None, None, None)]
    # Review 2: the feed names no epoch, so no device counts the hook as live while nothing can be routed
    with watch.hub.pool.connection() as connection:
        assert "epoch" not in store.feed(connection, 0, watch.now())


def test_the_textfile_job_writes_the_delivery_figures(watch: Watch, tmp_path: Any) -> None:
    hook = create(admin(watch))
    before = sizes.SIZES.of("ping")
    delivery = gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(hook))
    assert send(watch, delivery).status_code == 200
    # ADR-2032 S0 (W4 of ADR-1937): the stored body's bytes count in memory after the commit, a replay adds nothing
    assert sizes.SIZES.of("ping") == before + len(delivery.body)
    assert send(watch, delivery, checked=False).status_code == 409
    assert sizes.SIZES.of("ping") == before + len(delivery.body)
    with watch.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, watch.now().timestamp())
    text = written.read_text(encoding="utf-8")
    assert 'agent_hub_github_deliveries_total{event="ping"} 1' in text
    assert f'agent_hub_github_delivery_bytes_total{{event="ping"}} {sizes.SIZES.of("ping")}' in text
    assert "agent_hub_github_delivery_stored_total" not in text  # the stored deliveries are deliveries_total
    assert "# TYPE agent_hub_github_requests_total counter" in text


def test_ping_and_an_event_no_reader_routes(watch: Watch) -> None:
    """ADR-1937 section 4.2: an event outside `deliveries.EVENTS` is stored all the same; the feed leaves it out."""
    hook = create(admin(watch))
    ping = gh.deliver("ping", gh.ping("DFX-Org", 70), secret_of(hook))
    answer = send(watch, ping)
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    star = gh.deliver("star", {"action": "created", **gh.repository(repo())}, secret_of(hook))
    answer = send(watch, star)
    assert (answer.status_code, answer.json()) == (200, {"status": "stored", "seq": 2})
    assert [row[1:] for row in stored(watch)] == [("ping", None, None, None, None, None)]
    assert [row[1:6] for row in raw_rows(watch)] == [
        (ping.delivery_id, "ping", None, "dfx-org", None),
        (star.delivery_id, "star", "created", "dfx-org", "dfx-org/agent"),
    ]
    assert counts(watch) == {("received", "ping"): 1, ("received", "star"): 1}


def test_every_event_github_sends_is_stored_byte_for_byte(watch: Watch) -> None:
    """ADR-1937 W1: a delivery of each of GitHub's 78 events - also `projects_v2_item`, whose name has digits, and
    `branch_protection_configuration` of 31 characters - is accepted and stored completely and in the clear: the body
    exactly as sent, its size and SHA-256, GitHub's headers with the signature, the event, action, owner and
    repository. Only the events of `deliveries.EVENTS` reach the feed of the platform devices."""
    hook = create(admin(watch), watch=watch)
    sent = gh.every_event(repo(), secret_of(hook))
    assert len(sent) == len(gh.EVENTS) == 78
    for delivery in sent:
        answer = send(watch, delivery)
        assert (answer.status_code, answer.json()["status"]) == (200, "stored"), (delivery.event, answer.text)
    rows = raw_rows(watch)
    assert [row[0] for row in rows] == list(range(1, 79))
    for delivery, row in zip(sent, rows, strict=True):
        _, delivery_id, event, action, owner, repository, headers, body, size, digest = row
        expected = gh.EVENTS[delivery.event]
        assert (delivery_id, event, action, owner) == (delivery.delivery_id, delivery.event, expected.action, "dfx-org")
        assert repository == ("dfx-org/agent" if expected.scope == gh.REPOSITORY else None), event
        assert bytes(body) == delivery.body
        assert (size, bytes(digest)) == (len(delivery.body), hashlib.sha256(delivery.body).digest())
        assert headers == {name.lower(): value for name, value in delivery.headers.items()}
        assert deliveries.signature_valid(headers["x-hub-signature-256"], bytes(body), [secret_of(hook)]) == 0
    assert [row[1] for row in stored(watch)] == [d.event for d in sent if d.event in deliveries.EVENTS]
    assert counts(watch) == {("received", event): 1 for event in gh.EVENTS}


def test_an_event_name_github_may_add_later_is_stored(watch: Watch) -> None:
    """ADR-1937 section 4.2: the route keeps no list of events; a name the code has never seen is stored, one that no
    event of GitHub can be (upper case, a space, a leading digit or underscore, more than 64 characters) is refused at
    the headers."""
    hook = create(admin(watch))
    for event in ("some_new_event_v3", "a" * 64):
        delivery = gh.deliver(event, gh.event_payload(event, repo()), secret_of(hook))
        assert send(watch, delivery).status_code == 200, event
    for event in ("Push", "check run", "2fa_event", "_hidden", "a" * 65):
        delivery = gh.deliver(event, gh.event_payload("push", repo()), secret_of(hook))
        answer = send(watch, delivery, checked=False)
        assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid"), event
    assert [row[2] for row in raw_rows(watch)] == ["some_new_event_v3", "a" * 64]
    assert counts(watch)[("refused", "headers")] == 5


def test_the_request_stores_and_the_relay_hands_on_after_the_commit(
    watch: Watch, published: publish.MemoryPublisher
) -> None:
    """ADR-1937 section 4.5: the request stores the delivery and answers; the feed row, the pull reader's hand-off and
    the hint to the platform devices come from the relay after the commit, once per delivery."""
    hook = create(admin(watch), watch=watch)
    platform = watch.world.device("platform")
    run = CheckRun(1, "test", SHA, "completed", "failure")
    delivery = gh.deliver("check_run", gh.check_run(repo(), run, "completed", 1000, [12]), secret_of(hook))
    answer = post(watch, delivery)
    assert (answer.status_code, answer.json()) == (200, {"status": "stored", "seq": 1})
    assert len(raw_rows(watch)) == 1
    assert stored(watch) == []
    assert hints(published) == []
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(0,)]
    assert relayed(watch) == 1
    assert stored(watch) == [(delivery.delivery_id, "check_run", "completed", "dfx-org/agent", SHA, 12, "failure")]
    assert UUID(platform.id) in hints(published)
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(1,)]
    # the feed keeps the delivery's own time of arrival, so the lag is measured as before
    same = "SELECT d.received_at = r.received_at FROM hub.github_delivery d, hub.github_delivery_raw r"
    assert watch.desk.rows(same) == [(True,)]
    published.clear()
    assert relayed(watch) == 0
    assert len(stored(watch)) == 1
    assert hints(published) == []


def test_a_delivery_the_feed_cannot_take_stays_stored_and_is_handed_on_again(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1937 section 4.5: a failing feed row rolls the relay's step back - the stored row stays, the position stays,
    nothing behind it is handed on ahead of it, and the next pass hands both on in order; the feed never skips one."""
    hook = create(admin(watch), watch=watch)
    first = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    second = gh.deliver("push", gh.push(repo(), "refs/heads/main", SHA, OTHER_SHA, 1001), secret_of(hook))
    original = store.record

    def failing(connection: Any, delivery_id: str, *args: Any) -> int | None:
        if delivery_id == first.delivery_id:
            raise ValueError("the platform key could not be read")
        return original(connection, delivery_id, *args)

    monkeypatch.setattr(store, "record", failing)
    post(watch, first)
    post(watch, second)
    with pytest.raises(ValueError, match="platform key"):
        relayed(watch)
    assert [row[1] for row in raw_rows(watch)] == [first.delivery_id, second.delivery_id]
    assert stored(watch) == []
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(0,)]
    monkeypatch.setattr(store, "record", original)
    assert relayed(watch) == 2
    assert [row[0] for row in stored(watch)] == [first.delivery_id, second.delivery_id]
    assert counts(watch) == {("received", "push"): 2}
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(2,)]


@pytest.mark.parametrize("date", ["9999-12-31T23:59:59-12:00", "0001-01-01T00:00:00+14:00"])
def test_a_commit_s_date_outside_utc_holds_no_later_delivery(watch: Watch, date: str) -> None:
    """Whoever commits chooses the commit's date, and the time of a push is that date: one that UTC cannot name (a year
    after 9999 or before 1) is no time, and the relay hands that push and every later delivery on. Red on the old code:
    each pass raised `OverflowError` at that push, and nothing behind it reached the feed any more."""
    hook = create(admin(watch), watch=watch)
    push = gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000)
    push["head_commit"]["timestamp"] = date
    first = gh.deliver("push", push, secret_of(hook))
    second = gh.deliver("push", gh.push(repo(), "refs/heads/main", SHA, OTHER_SHA, 1001), secret_of(hook))
    post(watch, first)
    post(watch, second)
    assert relayed(watch) == 2
    assert [(row[0], row[4]) for row in stored(watch)] == [(first.delivery_id, SHA), (second.delivery_id, OTHER_SHA)]
    assert deliveries.extract("push", push).sent_at is None


def test_a_relay_that_breaks_hands_the_delivery_on_again(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure outside the savepoint (the connection, the move of the position) rolls the whole step back: the
    position stays, and the next pass hands the same delivery on once."""
    hook = create(admin(watch), watch=watch)
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    post(watch, delivery)
    original = store.advance

    def broken(*args: Any, **named: Any) -> None:
        raise RuntimeError("the connection broke")

    monkeypatch.setattr(store, "advance", broken)
    with pytest.raises(RuntimeError):
        relayed(watch)
    assert stored(watch) == []
    monkeypatch.setattr(store, "advance", original)
    assert relayed(watch) == 1
    assert [row[0] for row in stored(watch)] == [delivery.delivery_id]


def test_a_stored_body_no_reader_can_parse_is_passed_over_and_kept(watch: Watch) -> None:
    """The request stores only a JSON object; a row of another writer whose body is no JSON or no object is handed to
    no reader, kept, and the relay goes on behind it."""
    hook = create(admin(watch), watch=watch)
    for seq, body in ((1, b"not json"), (2, b"[]")):
        watch.desk.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
            " received_at) VALUES (%s, %s, %s, 'push', '{}', %s, %s, %s, now())",
            seq,
            f"other-{seq}",
            UUID(hook["id"]),
            body,
            len(body),
            hashlib.sha256(body).digest(),
        )
    assert relayed(watch) == 2
    assert stored(watch) == []
    assert len(raw_rows(watch)) == 2
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(2,)]


def test_a_pass_hands_on_at_most_its_limit_and_hints_as_it_goes(
    watch: Watch, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass ends at its limit (the next one goes on from there), hints the platform devices after every `HINT_EVERY`
    feed rows and once at its end, and the job runs one pass."""
    hook = create(admin(watch), watch=watch)
    platform = UUID(watch.world.device("platform").id)
    for _ in range(3):
        post(watch, gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(hook)))
    assert relay.drain(watch.hub.app.state.hub, limit=1) == 1
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(1,)]
    assert hints(published).count(platform) == 1
    published.clear()
    monkeypatch.setattr(relay, "HINT_EVERY", 1)
    relay.run_job(watch.hub.app.state.hub)
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(3,)]
    assert hints(published).count(platform) == 2
    assert len(stored(watch)) == 3


def test_only_github_s_delivery_headers_are_kept_and_bounded() -> None:
    """`headers_of`: GitHub's headers in lower case; a value over `MAX_HEADER_VALUE`, one with a NUL and every header
    after `MAX_HEADERS` are left out, and so is every header that is not GitHub's."""
    items = [
        ("X-GitHub-Event", "push"),
        ("X-Hub-Signature-256", "sha256=" + "0" * 64),
        ("Content-Type", "application/json"),
        ("X-Forwarded-For", "192.0.2.1"),
        ("X-GitHub-Long", "x" * (deliveries.MAX_HEADER_VALUE + 1)),
        ("X-GitHub-Nul", "a\x00b"),
        *((f"X-GitHub-Extra-{n}", str(n)) for n in range(deliveries.MAX_HEADERS)),
    ]
    found = deliveries.headers_of(items)
    assert len(found) == deliveries.MAX_HEADERS
    assert found["x-github-event"] == "push"
    assert found["content-type"] == "application/json"
    assert "x-forwarded-for" not in found
    assert "x-github-long" not in found
    assert "x-github-nul" not in found
    assert f"x-github-extra-{deliveries.MAX_HEADERS - 1}" not in found
    assert deliveries.headers_of([("x-github-event", "a"), ("X-GitHub-Event", "b")]) == {"x-github-event": "b"}


def test_one_relay_at_a_time_and_none_waits(watch: Watch) -> None:
    """While one relay holds its lock, another one hands nothing on and returns at once (a try, no wait)."""
    hook = create(admin(watch), watch=watch)
    post(watch, gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(hook)))
    with watch.hub.pool.connection() as holder, holder.transaction():
        assert store.relay_lock(holder)
        assert relayed(watch) == 0
    assert relayed(watch) == 1


def test_a_redelivery_of_a_delivery_the_feed_holds_from_before_is_stored_once_more_in_full(watch: Watch) -> None:
    """A delivery of before W1 is in the feed without its body; GitHub's redelivery of it (same delivery ID) is now
    stored whole, and the relay hands it to no reader a second time."""
    hook = create(admin(watch), watch=watch)
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), secret_of(hook))
    with watch.hub.pool.connection() as connection, connection.transaction():
        found = deliveries.extract("push", json.loads(delivery.body))
        assert store.record(connection, delivery.delivery_id, UUID(hook["id"]), found, watch.now()) == 1
    assert send(watch, delivery).status_code == 200
    assert [row[1] for row in raw_rows(watch)] == [delivery.delivery_id]
    assert len(stored(watch)) == 1
    assert send(watch, delivery, checked=False).status_code == 409


def test_a_stored_delivery_is_never_changed_or_deleted(watch: Watch) -> None:
    """E-66: the writer may only read and insert (the triggers refuse a change of any role, `test_append_only`)."""
    hook = create(admin(watch))
    send(watch, gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(hook)))
    with watch.hub.pool.connection() as connection:
        for statement in (
            "UPDATE hub.github_delivery_raw SET body = '\\x00'",
            "DELETE FROM hub.github_delivery_raw",
            "TRUNCATE hub.github_delivery_raw",
        ):
            with pytest.raises(psycopg.Error), connection.transaction():
                connection.execute(statement)
    assert len(raw_rows(watch)) == 1


def test_the_double_offers_every_event_by_its_kinds_of_webhook() -> None:
    """ADR-1937 section 3: of GitHub's 78 events an organization webhook brings 66, an App's 70, both 60, neither 2."""
    org = {name for name, kinds in gh.HOOK_KINDS.items() if gh.ORG_HOOK in kinds}
    app = {name for name, kinds in gh.HOOK_KINDS.items() if gh.APP_HOOK in kinds}
    assert (len(gh.EVENTS), len(org), len(app), len(org & app)) == (78, 66, 70, 60)
    assert set(gh.EVENTS) - org - app == {"marketplace_purchase", "sponsorship"}
    assert app - org == {
        "deployment_protection_rule",
        "deployment_review",
        "github_app_authorization",
        "installation",
        "installation_repositories",
        "installation_target",
        "merge_group",
        "repository_dispatch",
        "security_advisory",
        "workflow_dispatch",
    }
    assert org - app == {
        "package",
        "projects_v2",
        "projects_v2_item",
        "projects_v2_status_update",
        "repository_import",
        "repository_vulnerability_alert",
    }
    assert all(deliveries.EVENT_RE.fullmatch(name) for name in gh.EVENTS)
    assert set(gh.EVENTS) >= deliveries.EVENTS


def test_every_event_keeps_only_its_routed_fields(watch: Watch) -> None:
    hook = create(admin(watch), watch=watch)
    secret, found = secret_of(hook), repo()
    pull = found.pulls[12]
    payloads = [
        ("check_suite", gh.check_suite(found, SHA, "completed", 1000, conclusion="success", pulls=[12])),
        ("workflow_run", gh.workflow_run(found, SHA, "requested", 1000, pulls=[12])),
        ("status", gh.status(found, CommitStatus(5, SHA, "ci", "pending"), 1000)),
        ("pull_request", gh.pull_request(found, pull, "synchronize", 1000)),
        ("pull_request_review", {**gh.pull_request(found, pull, "submitted", 1000), "review": {"state": "approved"}}),
        (
            "issue_comment",
            {
                "action": "created",
                "issue": {"number": 12, "pull_request": {}},
                "comment": {"updated_at": "2026-01-01T00:00:00Z"},
                **gh.repository(found),
            },
        ),
        ("issue_comment", {"action": "created", "issue": {"number": 3}, **gh.repository(found)}),
        ("push", gh.push(found, "refs/heads/gone", SHA, "0" * 40, 1000)),
    ]
    for event, payload in payloads:
        assert send(watch, gh.deliver(event, payload, secret)).status_code == 200
    assert [row[1:] for row in stored(watch)] == [
        ("check_suite", "completed", "dfx-org/agent", SHA, 12, "success"),
        ("workflow_run", "requested", "dfx-org/agent", SHA, 12, "requested"),
        ("status", None, "dfx-org/agent", SHA, None, "pending"),
        ("pull_request", "synchronize", "dfx-org/agent", SHA, 12, "open"),
        ("pull_request_review", "submitted", "dfx-org/agent", SHA, 12, "open"),
        ("issue_comment", "created", "dfx-org/agent", None, 12, None),
        ("issue_comment", "created", "dfx-org/agent", None, None, None),
        ("push", None, "dfx-org/agent", None, None, None),
    ]


def test_only_platform_devices_read_the_feed(watch: Watch) -> None:
    hook = create(admin(watch), watch=watch)
    platform, org_device = watch.world.device("platform"), watch.own
    # the scene's org device as its organization's own device (it is a member of `mine`)
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.mine.id, org_device.id)
    reader = watch.fleet.client(platform)
    start = reader.get("/v1/device/github-events")
    assert start.status_code == 200, start.text
    # `epoch`: the certified epoch new deliveries are sealed for
    assert start.json() == {"events": [], "next": 0, "more": False, "epoch": 1, "hooks": [{"owner": "dfx-org"}]}
    secret = secret_of(hook)
    for n in range(3):
        sha = f"{n + 1:x}" * 40
        assert (
            send(
                watch, gh.deliver("status", gh.status(repo(), CommitStatus(n, sha, "ci", "success"), 1000), secret)
            ).status_code
            == 200
        )
    answer = reader.get("/v1/device/github-events", params={"after": "0"}).json()
    assert [item["seq"] for item in answer["events"]] == [1, 2, 3]
    assert answer["next"] == 3
    assert answer["more"] is False
    first = answer["events"][0]
    assert set(first) == {"seq", "event", "epoch", "sealed", "received_at"}  # nothing routed in the clear
    assert (first["seq"], first["event"], first["epoch"]) == (1, "status", 1)
    assert opened(first["epoch"], 1, first["sealed"]) == {
        "head_sha": "1" * 40,
        "number": None,
        "repo": "dfx-org/agent",
        "state": "success",
    }
    assert answer["hooks"][0]["owner"] == "dfx-org"
    assert "delivered_at" in answer["hooks"][0]
    # Review 1: a runner of before the sealing goes live on `last_delivery_at`; the hub, updated first, never names it,
    # so such a runner keeps ADR-798's windows instead of waiting on events it cannot route
    assert "last_delivery_at" not in answer["hooks"][0]
    assert reader.get("/v1/device/github-events", params={"after": "3"}).json()["events"] == []
    with watch.hub.pool.connection() as connection:
        page = store.feed(connection, 0, watch.now(), limit=2)
    assert ([item["seq"] for item in page["events"]], page["next"], page["more"]) == ([1, 2], 2, True)
    refused = watch.fleet.client(org_device).get("/v1/device/github-events")
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    bad = reader.get("/v1/device/github-events", params={"after": "-1"}, extensions=NO_CONTRACT)
    assert bad.status_code == 400


def test_polls_of_the_feed_with_a_moving_after_are_one_read(watch: Watch) -> None:
    """ADR-063 section 3, addendum of 2026-12-14: `after` is the device's position in the feed, not a new read - its
    polls are one row and a counted repeat per window, not a row per poll."""
    create(admin(watch), watch=watch)
    platform = watch.world.device("platform")
    reader = watch.fleet.client(platform)
    for after in ("0", "1", "2"):
        assert reader.get("/v1/device/github-events", params={"after": after}).status_code == 200
    assert feed_reads(watch.hub, platform.id, "read.device.github_events") == (1, [2])


def test_the_feed_reads_the_kept_time_per_hook_not_the_history(watch: Watch) -> None:
    # every device reads the feed after each hint: the hooks' last deliveries come from the figures the feed's write
    # keeps, one row per hook by its key, never from the feed, whose rows of a quiet hook lie far back
    where, params = store._active(watch.now())
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(
            row[0] for row in connection.execute("EXPLAIN " + store.FEED_HOOKS.format(where=where), params)
        )
    assert "github_hook_delivered_pkey" in plan, plan
    assert "github_delivery" not in plan, plan


def test_operators_rotate_list_and_retire_hooks(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = admin(watch)
    for user in (watch.admin, admin(watch, "inviter")):
        refused = user.browser.post("/v1/platform/github-hooks", json={"owner": "dfx-org"})
        assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    first = create(operator)
    second = create(operator)
    assert second["rotated"] == [first["id"]]
    assert second["secret"] != first["secret"]
    # the old secret stays valid for a day, so GitHub can be switched without a gap
    old = gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(first))
    assert send(watch, old).status_code == 200
    watch.hub.clock.advance(store.ROTATE_GRACE_S + 1)
    operator = admin(watch)  # the first operator's browser session ended with the day
    again = gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(first))
    assert send(watch, again, checked=False).status_code == 401
    listed = admin(watch, "inviter").browser.get("/v1/platform/github-hooks")
    assert listed.status_code == 200, listed.text
    hooks = {item["id"]: item for item in listed.json()["hooks"]}
    assert hooks[first["id"]]["active"] is False
    assert hooks[first["id"]]["deliveries"] == 1
    assert hooks[second["id"]]["active"] is True
    assert "secret" not in json.dumps(listed.json())
    assert listed.json()["truncated"] is False
    # a longer list keeps the newest hooks and says that older ones were left out
    monkeypatch.setattr(store, "MAX_LISTED", 1)
    cut = admin(watch, "inviter").browser.get("/v1/platform/github-hooks").json()
    assert (cut["hooks"], cut["truncated"]) == (listed.json()["hooks"][:1], True)
    monkeypatch.undo()
    assert watch.world.user().browser.get("/v1/platform/github-hooks").status_code == 403
    retired = operator.browser.post(f"/v1/platform/github-hooks/{second['id']}/retire", json={})
    assert retired.json() == {"id": second["id"], "retired": True}
    assert operator.browser.post(f"/v1/platform/github-hooks/{second['id']}/retire", json={}).status_code == 404
    assert (
        operator.browser.post("/v1/platform/github-hooks/nope/retire", json={}, extensions=NO_CONTRACT).status_code
        == 404
    )
    assert (
        admin(watch, "inviter").browser.post(f"/v1/platform/github-hooks/{first['id']}/retire", json={}).status_code
        == 403
    )
    assert audit_rows(watch.desk, "github_hook.retire") == [
        ("user", UUID(operator.id), second["id"], {"owner": "dfx-org"})
    ]
    assert send(watch, gh.deliver("ping", gh.ping("dfx-org", 70), secret_of(second)), checked=False).status_code == 401
    # the rows stay (E-66)
    assert len(watch.desk.rows("SELECT id FROM hub.github_hook")) == 2


def test_at_most_twenty_hooks_are_active(watch: Watch) -> None:
    operator = admin(watch)
    for n in range(store.MAX_ACTIVE):
        create(operator, f"owner-{n}")
    refused = operator.browser.post("/v1/platform/github-hooks", json={"owner": "one-more"})
    assert (refused.status_code, refused.json()["error"]) == (413, "quota_exceeded")


def test_the_textfile_shows_deliveries_refusals_and_lag(watch: Watch) -> None:
    hook = create(admin(watch))
    sent_at = int((watch.now() - timedelta(seconds=4)).timestamp())
    run = CheckRun(1, "test", SHA, "completed", "success")
    assert (
        send(
            watch, gh.deliver("check_run", gh.check_run(repo(), run, "completed", sent_at), secret_of(hook))
        ).status_code
        == 200
    )
    assert (
        send(
            watch,
            gh.deliver("push", gh.push(repo(), "refs/heads/main", SHA, OTHER_SHA, sent_at), b"\x03" * 32),
            checked=False,
        ).status_code
        == 401
    )
    with watch.hub.pool.connection() as connection:
        found = store.measure(connection, watch.now())
    assert found.received == (("check_run", 1),)
    assert found.refused == (("signature", 1),)
    assert (found.lag_count, round(found.lag_max), round(found.lag_sum)) == (1, 4, 4)
    text = textfile.render(Sizes(1, ()), 1, 0.0, found)
    assert 'agent_hub_github_deliveries_total{event="check_run"} 1' in text
    assert 'agent_hub_github_deliveries_refused_total{reason="signature"} 1' in text
    assert f"agent_hub_github_delivery_lag_seconds_max {round(found.lag_max, 3)}" in text
    assert "agent_hub_github_delivery" not in textfile.render(Sizes(1, ()), 1, 0.0)
    # every event the hand-off takes has its line of failed hand-offs from the start (ADR-1137)
    assert found.handoff_failed == ()
    assert 'agent_hub_github_handoff_failures_total{event="push"} 0' in text


def test_the_textfile_shows_the_failed_hand_offs(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection, connection.transaction():
        store.count(connection, store.HANDOFF_FAILED, "push", watch.now())
        store.count(connection, store.HANDOFF_FAILED, "push", watch.now())
    with watch.hub.pool.connection() as connection:
        found = store.measure(connection, watch.now())
    assert (found.received, found.refused, found.handoff_failed) == ((), (), (("push", 2),))
    text = textfile.render(Sizes(1, ()), 1, 0.0, found)
    assert "# TYPE agent_hub_github_handoff_failures_total counter" in text
    assert 'agent_hub_github_handoff_failures_total{event="push"} 2' in text
    assert 'agent_hub_github_handoff_failures_total{event="check_run"} 0' in text
    # ADR-2032 S2: the hand-offs the relay leaves out on purpose, by their one reason, from the start
    assert 'agent_hub_github_handoff_skipped_total{reason="app_hook"} 0' in text
    with watch.hub.pool.connection() as connection, connection.transaction():
        store.count(connection, store.HANDOFF_SKIPPED, store.APP_HOOK, watch.now())
    with watch.hub.pool.connection() as connection:
        found = store.measure(connection, watch.now())
    assert found.handoff_skipped == (("app_hook", 1),)
    text = textfile.render(Sizes(1, ()), 1, 0.0, found)
    assert "# TYPE agent_hub_github_handoff_skipped_total counter" in text
    assert 'agent_hub_github_handoff_skipped_total{reason="app_hook"} 1' in text


def test_webhooks_have_a_rate_class_of_their_own() -> None:
    spec = make_spec(
        "POST", PATH, auth="anon", right="anon", read_resource=None, max_body=10, streaming=False, anon_limit="webhook"
    )
    assert spec.anon_limit == "webhook"
    assert WEBHOOK_PER_MINUTE >= 3000
    with pytest.raises(ValueError, match="anon_limit"):
        make_spec(
            "POST",
            PATH,
            auth="browser",
            right="anon",
            read_resource=None,
            max_body=10,
            streaming=False,
            anon_limit="webhook",
        )
    with pytest.raises(ValueError, match="anon_limit"):
        make_spec(
            "POST",
            PATH,
            auth="anon",
            right="anon",
            read_resource=None,
            max_body=10,
            streaming=False,
            anon_limit="other",
        )


def test_signatures_compare_every_secret() -> None:
    body = b"{}"
    secrets = [b"\x01" * 32, b"\x02" * 32, b"\x02" * 32]
    assert deliveries.signature_valid(deliveries.digest(secrets[1], body), body, secrets) == 1
    assert deliveries.signature_valid(None, body, secrets) is None
    assert deliveries.signature_valid("sha256=" + "G" * 64, body, secrets) is None


def test_the_key_is_the_pasted_hex() -> None:
    # GitHub's documented example: secret "It's a Secret to Everybody", payload "Hello, World!"
    body = b"Hello, World!"
    expected = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert deliveries.digest(b"It's a Secret to Everybody", body) == expected
    secret = bytes(range(32))
    assert deliveries.pasted_key(secret) == secret.hex().encode("ascii")
    assert len(deliveries.pasted_key(secret)) == 64


def test_extraction_drops_what_does_not_fit() -> None:
    assert deliveries.owner_of({}) is None
    assert deliveries.owner_of({"sender": {"login": "Some-User"}}) == "some-user"
    assert deliveries.repo_of({"repository": {"full_name": "no slash"}}) is None
    weird = deliveries.extract(
        "check_run",
        {
            "check_run": {
                "head_sha": "XYZ",
                "conclusion": "Bad Word",
                "status": 5,
                "pull_requests": [{"number": True}],
                "started_at": "not a time",
                "completed_at": "2026-01-01T00:00:00",
            }
        },
    )
    assert weird == deliveries.Delivery("check_run")
    assert deliveries.extract("Not-An-Event", {}) == deliveries.Delivery("other")
    assert deliveries.extract("workflow_job", {"action": "queued"}) == deliveries.Delivery("workflow_job", "queued")


def kept_and_counted(owner: psycopg.Connection[Any]) -> tuple[set[tuple[Any, ...]], set[tuple[Any, ...]]]:
    """Each hook's kept figures (`hub.github_hook_delivered`) and the same figures counted from the feed."""
    kept = owner.execute("SELECT hook_id, deliveries, last_received_at FROM hub.github_hook_delivered").fetchall()
    counted = owner.execute(
        "SELECT hook_id, count(*), max(received_at) FROM hub.github_delivery GROUP BY hook_id"
    ).fetchall()
    return {tuple(row) for row in kept}, {tuple(row) for row in counted}


def test_the_hook_list_shows_the_figures_the_feed_s_write_keeps(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """V-PR2114 (`docs/platform/hub-call-inventory.md`): the operator's list no longer counts the feed; the feed's write
    moves its hook's kept deliveries and newest delivery in the same statement (`store.RECORD`), and the list shows
    them - the same figures a count of the feed gives, a hook without a delivery 0 and no time."""
    operator = admin(watch)
    first = create(operator, "dfx-org", watch)
    second = create(operator, "other-org")
    silent = create(operator, "silent-org")
    for n in range(3):
        payload = gh.push(repo("dfx-org"), "refs/heads/main", "0" * 40, SHA, 1000 + n)
        assert send(watch, gh.deliver("push", payload, secret_of(first))).status_code == 200
        watch.hub.clock.advance(5)
    assert send(watch, gh.deliver("ping", gh.ping("other-org", 70), secret_of(second))).status_code == 200
    kept, counted = kept_and_counted(owner)
    assert kept == counted
    assert len(kept) == 2
    listed = {item["id"]: item for item in operator.browser.get("/v1/platform/github-hooks").json()["hooks"]}
    newest = {str(hook): last for hook, _n, last in counted}
    assert (listed[first["id"]]["deliveries"], listed[second["id"]]["deliveries"]) == (3, 1)
    assert listed[first["id"]]["last_delivery_at"] == format_time(newest[first["id"]])
    assert (listed[silent["id"]]["deliveries"], "last_delivery_at" in listed[silent["id"]]) == (0, False)
    # the list reads no row of the feed, whatever its length: its plan names only the hooks and their kept figures
    planned = [str(row[0]) for row in owner.execute("EXPLAIN " + store.LISTED_HOOKS, (store.MAX_LISTED + 1,))]
    scanned = {line.split(" on ")[1].split()[0] for line in planned if " on " in line}
    assert scanned == {"github_hook", "github_hook_delivered"}, planned


def test_the_hook_list_shows_the_newest_hook_first(watch: Watch) -> None:
    """The list's statement (`store.LISTED_HOOKS`) orders by `created_at` newest first: three hooks created in turn are
    listed in the reverse order."""
    operator = admin(watch)
    made = []
    for owner in ("first-org", "second-org", "third-org"):
        made.append(create(operator, owner, watch)["id"])
        watch.hub.clock.advance(5)
    listed = operator.browser.get("/v1/platform/github-hooks").json()["hooks"]
    assert [item["id"] for item in listed] == made[::-1]


def test_the_feed_s_write_keeps_the_newest_time_of_a_delivery_relayed_out_of_order(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """The route reads its clock before `store.store_raw` takes its lock, so a later `seq` can carry an earlier
    `received_at`: two stored deliveries of one hook in that order, then the real relay. The kept newest delivery stays
    the newest (`GREATEST` in `store.RECORD`), equal to the feed's `max(received_at)`, and the list shows it."""
    operator = admin(watch)
    hook = create(operator, "dfx-org", watch)
    early = watch.hub.clock()
    late = watch.hub.clock.advance(10)
    for n in range(2):  # the first stored (`seq` 1) arrived at `late`, the second (`seq` 2) at `early`
        payload = gh.push(repo("dfx-org"), "refs/heads/main", "0" * 40, SHA, 1000 + n)
        assert post(watch, gh.deliver("push", payload, secret_of(hook))).status_code == 200
        watch.hub.clock.advance(-10)
    arrived = watch.desk.rows("SELECT seq, received_at FROM hub.github_delivery_raw ORDER BY seq")
    assert [tuple(row) for row in arrived] == [(1, late), (2, early)]
    assert relayed(watch) == 2
    kept, counted = kept_and_counted(owner)
    assert kept == counted == {(UUID(hook["id"]), 2, late)}
    listed = {item["id"]: item for item in operator.browser.get("/v1/platform/github-hooks").json()["hooks"]}
    assert (listed[hook["id"]]["deliveries"], listed[hook["id"]]["last_delivery_at"]) == (2, format_time(late))


def test_the_migration_fills_the_kept_figures_from_the_feed(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """The fill of migration `20261222203238_github_hook_delivered`, run as written, with its own step (read from the
    migration, `fill_step_rows`), on a feed of two hooks with sparse `seq` around the first step's end: a row at exactly
    that end (counted once, in the first step) and a row of the second step whose `received_at` is earlier than its
    hook's rows of the first step (the newest time stays). It gives each hook the feed's count and newest time, as the
    feed's write then keeps them."""
    step = fill_step_rows()
    hook = create(admin(watch), "dfx-org", watch)
    for n in range(2):  # two times of arrival, so the fill's newest time is pinned
        payload = gh.push(repo("dfx-org"), "refs/heads/main", "0" * 40, SHA, 1000 + n)
        assert send(watch, gh.deliver("push", payload, secret_of(hook))).status_code == 200
        watch.hub.clock.advance(5)
    [(newest,)] = owner.execute("SELECT max(received_at) FROM hub.github_delivery").fetchall()
    other = UUID(uuid7())
    owner.execute(
        "INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, received_at) VALUES (%s, 'edge', %s,"
        " 'push', %s), (%s, 'late-seq', %s, 'push', %s)",
        (step, other, newest, step + 1, UUID(hook["id"]), newest - timedelta(hours=1)),
    )
    expected = kept_and_counted(owner)[1]
    assert expected == {(UUID(hook["id"]), 3, newest), (other, 1, newest)}
    owner.execute("DELETE FROM hub.github_hook_delivered")
    text = MIGRATION.read_text()
    owner.execute(text[text.index("DO $do$") : text.index("$do$;") + len("$do$")])
    kept, counted = kept_and_counted(owner)
    assert kept == counted == expected
