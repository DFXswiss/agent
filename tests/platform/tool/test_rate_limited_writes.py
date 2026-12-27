"""A request the hub refuses for the rate (`429 rate_limited`) against the hub double: the tool waits it out and sends
the same request again (`agent_platform.hub`), and a command that fails after it already wrote something says what it
did instead of leaving a second record to the caller's retry (production 2026-12-07: `subscriptions add` answered 429
after its record was written, and the retry created a second subscription of the same name)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import devicereq, tickets
from agent_platform import hub as hub_client
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.relay import relay
from .fakes.subscriptions import state_of
from .hubfake import HubFake, Json, Request, User
from .test_resource_choice import private_org
from .test_subscriptions_parallel import AUTHORIZE, ORG, parallel_device
from .test_tasks import default_wg

LIMITED = (429, {"error": "rate_limited"}, {"Retry-After": "1"})
REQUESTS = ("POST", "/v1/device-requests")
RELEASED = ("--org", ORG, "--email", "seat@example.com")
"""The options of a record written before its login, which names its account from the start (ADR-1892 section 6e)."""


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> list[float]:
    """Polls without a pause, and the waits for the rate recorded instead of slept."""
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    state_of(hub).announce = True
    slept: list[float] = []
    monkeypatch.setattr(hub_client, "time", SimpleNamespace(sleep=slept.append))
    return slept


def refused(times: int, answer: tuple[Any, ...] = LIMITED) -> Any:
    """A hook that answers `answer` to the first `times` requests of its route, then lets the route run."""
    left = [times]

    def hook(_body: Json | None, _request: Request) -> tuple[Any, ...] | None:
        if left[0] == 0:
            return None
        left[0] -= 1
        return answer

    return hook


def test_add_waits_out_the_rate_and_writes_one_record(
    tool: Tool, hub: HubFake, account: User, quick: list[float]
) -> None:
    """The incident: the record is written, the login request is refused for the rate. The refusal had no effect, so
    the tool sends the login again after `Retry-After` and the command succeeds with the one record it wrote."""
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    hub.hooks[REQUESTS] = refused(2)
    code, added = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")
    assert code == 0, added
    assert added["step"] == "authorize"
    assert list(state_of(hub).records) == [added["subscription_id"]]
    assert len(relay(hub).requests) == 1
    assert quick == [1.0, 1.0]


def test_add_names_the_written_record_when_its_login_cannot_be_sent(
    tool: Tool, hub: HubFake, account: User, quick: list[float]
) -> None:
    """Still refused after the waits of one request (`RATE_WAIT_MAX_S`): a refusal for the rate may answer a repeat of
    a send whose answer was lost, so the failure names the record it wrote, the login's request and the command that
    follows it; that one answers `not_found` (nothing was sent), and `login --id` logs the record in without a second
    one."""
    parallel_device(tool, hub, account)
    hub.hooks[REQUESTS] = refused(1000)
    code, failed = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")
    assert (code, failed["error"], failed["hub_error"], failed["retry_after"]) == (1, "hub_refused", "rate_limited", 1)
    record, request = failed["subscription_id"], failed["request_id"]
    assert list(state_of(hub).records) == [record]
    assert failed["resume"] == f"agent-platform subscriptions check --request {request}"
    assert sum(quick) == hub_client.RATE_WAIT_MAX_S
    del hub.hooks[REQUESTS]
    code, checked = tool.run(*failed["resume"].split()[1:])
    assert (code, checked["error"], checked["hub_error"]) == (1, "hub_refused", "not_found"), checked
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    code, resumed = tool.run("subscriptions", "login", "--id", record, "--wait", "0")
    assert code == 0, resumed
    assert resumed["subscription_id"] == record
    assert list(state_of(hub).records) == [record]


def test_add_names_the_record_whose_write_failed_after_it_may_have_taken_effect(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's own write: its first send takes effect, its answer is lost and every send again is refused for the
    rate (the signed client's repeat on a reused connection). The failure names the record, and its `resume` logs it
    in without a second record."""
    parallel_device(tool, hub, account)
    handle = hub.handle
    sends: list[str] = []

    def lost(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if method != "PUT" or not target.startswith("/v1/subscriptions/"):
            return handle(method, target, headers, raw)
        if not sends:
            handle(method, target, headers, raw)  # only the first send is processed, its answer is lost
        sends.append(target)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (*LIMITED[:2], signed, LIMITED[2])

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost)
        failed = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")[1]
    assert len(sends) > 1
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "rate_limited")
    [stored] = state_of(hub).records
    assert failed["subscription_id"] == stored
    assert failed["resume"] == f"agent-platform subscriptions login --id {stored}"
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    resumed = tool.run(*failed["resume"].split()[1:], "--wait", "0")[1]
    assert resumed["subscription_id"] == stored, resumed
    assert list(state_of(hub).records) == [stored]


def test_a_record_whose_first_answer_was_lost_is_answered_as_unchanged_on_the_resend(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's own write: its first send takes effect, its answer is lost, the repeat is refused once for the rate
    and the resend of the identical record is answered as unchanged (as the hub does): one record, one login."""
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    handle = hub.handle
    sends: list[str] = []

    def lost_once(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if method != "PUT" or not target.startswith("/v1/subscriptions/") or len(sends) >= 2:
            return handle(method, target, headers, raw)
        if not sends:
            handle(method, target, headers, raw)  # only the first send is processed, its answer is lost
        sends.append(target)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (*LIMITED[:2], signed, LIMITED[2])

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost_once)
        code, added = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")
    assert code == 0, added
    assert len(sends) == 2
    assert list(state_of(hub).records) == [added["subscription_id"]]
    assert len(relay(hub).requests) == 1


def test_a_written_record_whose_login_the_hub_refused_is_named(tool: Tool, hub: HubFake, account: User) -> None:
    """The record is written, the hub refuses its login (verified, nothing sent): the failure names the record and the
    command that sends its login, no request; that command logs it in without a second record."""
    parallel_device(tool, hub, account)
    hub.hooks[REQUESTS] = refused(1, (403, {"error": "forbidden"}))
    failed = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "forbidden"), failed
    [record] = state_of(hub).records
    assert failed["subscription_id"] == record
    assert failed["resume"] == f"agent-platform subscriptions login --id {record}"
    assert "request_id" not in failed
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    resumed = tool.run(*failed["resume"].split()[1:], "--wait", "0")[1]
    assert resumed["subscription_id"] == record, resumed
    assert list(state_of(hub).records) == [record]


def test_a_record_whose_write_the_hub_refused_is_not_named(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A verified refusal of the record's own write (`PUT /v1/subscriptions/{id}`) wrote nothing: the failure names no
    record and no `resume`, and the command may simply be run again."""
    parallel_device(tool, hub, account)
    handle = hub.handle

    def forbidden(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if method != "PUT" or not target.startswith("/v1/subscriptions/"):
            return handle(method, target, headers, raw)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (403, {"error": "forbidden"}, signed, {})

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", forbidden)
        failed = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "forbidden"), failed
    assert not {"subscription_id", "resume", "request_id"} & set(failed)
    assert state_of(hub).records == {}
    assert relay(hub).requests == {}


def test_add_without_a_record_of_its_own_fails_as_before(tool: Tool, hub: HubFake, account: User) -> None:
    """A login that writes no record before it is sent (the device stores it) names nothing when it cannot be sent."""
    parallel_device(tool, hub, account)
    hub.hooks[REQUESTS] = refused(1, (403, {"error": "forbidden"}))
    failed = tool.run("subscriptions", "add", "--name", "Plain", "--wait", "0")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "forbidden")
    assert not {"subscription_id", "resume"} & set(failed)
    assert state_of(hub).records == {}


def test_a_login_whose_send_may_have_taken_effect_is_named(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The login's own send: the first one takes effect, its answer is lost and every send again is refused for the
    rate. Without a record of its own the device may run the login and write the subscription all the same, so the
    failure names the login's request and the command that follows it (not a second `add`); that command finds the
    one login."""
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    handle = hub.handle
    sends: list[str] = []

    def lost(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if (method, target) != REQUESTS:
            return handle(method, target, headers, raw)
        if not sends:
            handle(method, target, headers, raw)  # only the first send is processed, its answer is lost
        sends.append(target)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (*LIMITED[:2], signed, LIMITED[2])

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost)
        failed = tool.run("subscriptions", "add", "--name", "Plain", "--wait", "0")[1]
    assert len(sends) > 1
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "rate_limited")
    request = failed["request_id"]
    assert list(relay(hub).requests) == [request]
    assert "subscription_id" not in failed
    assert failed["resume"] == f"agent-platform subscriptions check --request {request}"
    code, checked = tool.run(*failed["resume"].split()[1:])
    assert code == 0, checked
    assert checked["step"] == "authorize"
    assert list(relay(hub).requests) == [request]


def test_a_failure_after_the_login_was_sent_names_the_request(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The login runs at the device: the failure names it and the command that follows it. A failed login of a record
    that exists names the command that starts it again for that record; one of a record the device was to write left
    nothing behind and names nothing."""
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    handle = hub.handle

    def broken(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        found = handle(method, target, headers, raw)
        if method == "GET" and target.startswith("/v1/device-requests/"):
            return (403, {"error": "forbidden"}, found[2])
        return found

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", broken)
        failed = tool.run("subscriptions", "add", "--name", "Sven", *RELEASED, "--wait", "0")[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "forbidden")
    [request] = relay(hub).requests
    [record] = state_of(hub).records
    assert (failed["request_id"], failed["subscription_id"]) == (request, record)
    assert failed["resume"] == f"agent-platform subscriptions check --request {request}"
    relay(hub).script["claude.login"] = [[({"step": "failed", "code": "timeout"}, True)]] * 2
    lost = tool.run("subscriptions", "add", "--name", "Ida", *RELEASED, "--wait", "5")[1]
    assert (lost["error"], lost["failure"]) == ("device_request_failed", "timeout")
    assert lost["subscription_id"] in state_of(hub).records
    assert lost["resume"] == f"agent-platform subscriptions login --id {lost['subscription_id']}"
    plain = tool.run("subscriptions", "add", "--name", "Ida", "--wait", "5")[1]
    assert (plain["error"], plain["failure"]) == ("device_request_failed", "timeout")
    assert not {"subscription_id", "resume"} & set(plain)


@pytest.mark.parametrize("extra", [(), RELEASED])
def test_a_failed_screen_take_over_names_the_login_that_goes_on(
    tool: Tool, hub: HubFake, account: User, extra: tuple[str, ...]
) -> None:
    """`--vnc`: the device has no screen for the check for humans (`vnc.open` fails). That is no failure of the login,
    which still runs at the device: the failure names the login's request and the command that follows it, with or
    without a record written first."""
    device = parallel_device(tool, hub, account)
    state_of(hub).screens.add(device)
    relay(hub).script["claude.login"] = [[({"step": "needs_human", "vnc_available": True}, False)]]
    relay(hub).script["vnc.open"] = [[({"step": "failed", "code": "no_screen"}, True)]]
    argv = ("subscriptions", "add", "--name", "Ada", "--automatic", "--vnc", *extra, "--wait", "5")
    failed = tool.run(*argv)[1]
    assert (failed["error"], failed["failure"]) == ("device_request_failed", "no_screen")
    [login] = [key for key, row in relay(hub).requests.items() if row["kind"] == "claude.login"]
    assert failed["request_id"] == login
    assert failed["resume"] == f"agent-platform subscriptions check --request {login}"
    assert list(state_of(hub).records) == ([failed["subscription_id"]] if extra else [])


def test_the_waits_of_one_request_are_bounded(tool: Tool, hub: HubFake, account: User, quick: list[float]) -> None:
    """A `Retry-After` the rest of the bound cannot hold ends the waits at once; without a usable one the tool waits
    `RATE_FALLBACK_S`; another refusal is never waited out."""
    wg = default_wg(hub, account)
    route = ("POST", "/v1/tasks")
    hub.hooks[route] = refused(1000, (429, {"error": "rate_limited"}, {"Retry-After": "20"}))
    failed = tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]
    assert (failed["hub_error"], failed["retry_after"]) == ("rate_limited", 20)
    assert quick == [20.0]
    assert hub.tasks == {}
    quick.clear()
    hub.hooks[route] = refused(1, (429, {"error": "rate_limited"}))
    created = tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]
    assert created["ok"] is True, created
    assert quick == [hub_client.RATE_FALLBACK_S]
    quick.clear()
    hub.hooks[route] = refused(1, (403, {"error": "forbidden"}))
    assert tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]["hub_error"] == "forbidden"
    assert quick == []


def test_rate_pause_reads_only_a_refusal_for_the_rate() -> None:
    limited = PlatformError("hub_refused", hub_error="rate_limited", status=429, retry_after=3)
    assert hub_client.rate_pause(limited) == 3.0
    assert hub_client.rate_pause(PlatformError("hub_refused", hub_error="rate_limited")) == hub_client.RATE_FALLBACK_S
    assert hub_client.rate_pause(PlatformError("hub_refused", hub_error="forbidden")) is None
    assert hub_client.rate_pause(PlatformError("hub_unreachable", hub_error="rate_limited")) is None


def test_only_a_failure_the_hub_did_not_decide_may_have_taken_effect() -> None:
    """A lost or unverifiable answer and a refusal for the rate (it may answer a repeat after a lost answer) leave the
    outcome open; a key the hub does not accept and any other verified refusal mean the hub did nothing."""
    taken = hub_client.may_have_taken_effect
    assert taken(PlatformError("hub_refused", hub_error="rate_limited", status=429))
    assert taken(PlatformError("hub_refused", reason="response_invalid"))
    assert taken(PlatformError("hub_unreachable"))
    assert not taken(PlatformError("hub_refused", hub_error="forbidden", status=403))
    assert not taken(PlatformError("agent_revoked"))
    assert not taken(PlatformError("not_paired", hub_error="key_unknown"))
    assert not taken(PlatformError("invalid_argument", reason="topic_invalid"))  # refused before any send


def test_a_login_the_hub_refused_for_the_key_names_no_request(tool: Tool, hub: HubFake, account: User) -> None:
    """`POST /v1/device-requests` refused for an unknown key: nothing was sent, so the failure names no request."""
    parallel_device(tool, hub, account)
    hub.hooks[REQUESTS] = refused(1, (401, {"error": "key_unknown"}))
    failed = tool.run("subscriptions", "add", "--name", "Plain", "--wait", "0")[1]
    assert failed["error"] == "not_paired", failed
    assert not {"request_id", "resume"} & set(failed)
    assert relay(hub).requests == {}


def test_a_failed_create_names_its_task_and_create_with_id_creates_no_second(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A failed create names the ID it used; the same command with `--id` creates the task once, and an `id_conflict`
    of a task of that workgroup (an earlier attempt sealed it) is that task, of another workgroup the refusal."""
    wg = default_wg(hub, account)
    route = ("POST", "/v1/tasks")
    hub.hooks[route] = refused(1, (503, {"error": "unavailable"}))
    failed = tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]
    assert (failed["hub_error"], hub.tasks) == ("unavailable", {})
    task = failed["task_id"]
    created = tool.run("task", "create", "--wg", wg, "--text", "Hello", "--id", task)[1]
    assert (created["ok"], created["task_id"], list(hub.tasks)) == (True, task, [task])
    # the command again: its new sealing under the known ID is refused (`id_conflict`), the task is the answer
    again = tool.run("task", "create", "--wg", wg, "--text", "Hello", "--id", task)[1]
    assert (again["task_id"], again["existing"], again["wg_id"]) == (task, True, wg)
    assert again["session_id"] == hub.tasks[task]["task"].get("main_session_id")
    assert list(hub.tasks) == [task]
    hub.tasks[task]["task"]["wg_id"] = other = uuid7()
    foreign = tool.run("task", "create", "--wg", wg, "--text", "Hello", "--id", task)[1]
    assert (foreign["error"], foreign["hub_error"], foreign["task_id"]) == ("hub_refused", "id_conflict", task)
    hub.tasks[task]["task"]["wg_id"] = wg
    assert other != wg
    assert tool.run("task", "create", "--wg", wg, "--text", "Hello", "--id", "x")[1]["error"] == "invalid_argument"
    assert list(hub.tasks) == [task]


def test_a_capture_whose_send_may_have_taken_effect_names_its_task_and_capture_with_id_creates_no_second(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`task capture` in the incident's case: the first send takes effect, its answer is lost and every send again is
    refused for the rate. The failure names the task; the same command with `--id` answers that task (`existing`)
    instead of capturing a second one, and a topic of `--new-topic` is named too, so the repetition writes no second
    one. A verified refusal names nothing, and a malformed `--id` is refused."""
    wg = default_wg(hub, account)
    handle = hub.handle
    sends: list[str] = []

    def lost(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if (method, target) != ("POST", "/v1/tasks"):
            return handle(method, target, headers, raw)
        if not sends:
            handle(method, target, headers, raw)  # only the first send is processed, its answer is lost
        sends.append(target)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (*LIMITED[:2], signed, LIMITED[2])

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost)
        failed = tool.run("task", "capture", "--wg", wg, "--title", "Look at it")[1]
    assert len(sends) > 1
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "rate_limited")
    [task] = hub.tasks
    assert failed["task_id"] == task
    again = tool.run("task", "capture", "--wg", wg, "--title", "Look at it", "--id", task)[1]
    assert (again["task_id"], again["existing"], again["wg_id"]) == (task, True, wg), again
    assert list(hub.tasks) == [task]
    # with `--new-topic` the topic is written before the task: the failure names it, and the repetition with
    # `--topic` leaves one topic and one task
    sends.clear()
    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost)
        topical = tool.run("task", "capture", "--wg", wg, "--title", "Pay", "--new-topic", "Payments")[1]
    assert (topical["hub_error"], len(hub.tasks)) == ("rate_limited", 2), topical
    other_task, topic = topical["task_id"], topical["topic_id"]
    repeated = tool.run("task", "capture", "--wg", wg, "--title", "Pay", "--id", other_task, "--topic", topic)[1]
    assert (repeated["task_id"], repeated["existing"]) == (other_task, True), repeated
    topics = tool.run("topic", "list", "--org", again["org_id"])[1]["topics"]
    assert topics == [{"topic_id": topic, "name": "Payments"}]
    assert sorted(hub.tasks) == sorted([task, other_task])
    hub.hooks[("POST", "/v1/tasks")] = refused(1, (403, {"error": "forbidden"}))
    plain = tool.run("task", "capture", "--wg", wg, "--title", "Other")[1]
    assert (plain["hub_error"], "task_id" in plain) == ("forbidden", False)
    malformed = tool.run("task", "capture", "--wg", wg, "--title", "Other", "--id", "x")[1]
    assert malformed["error"] == "invalid_argument"
    assert sorted(hub.tasks) == sorted([task, other_task])


def test_a_capture_names_a_new_topic_whose_write_may_have_taken_effect_and_a_task_it_captured_before_a_failure(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The topic of `--new-topic`: its write takes effect, its answer is lost and every send again is refused for the
    rate. The failure names the topic; `topic create --topic` with it and the repetition with `--topic` leave one topic.
    A failure after the task was captured (here the read of its answer) names the task and the topic; a topic that was
    not written (an invalid name, a verified refusal) is not named."""
    wg = default_wg(hub, account)
    handle = hub.handle
    sends: list[str] = []

    def lost(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        if (method, target) != ("POST", "/v1/events"):
            return handle(method, target, headers, raw)
        if not sends:
            handle(method, target, headers, raw)  # only the first send is processed, its answer is lost
        sends.append(target)
        signed = (headers["Agent-Key"], headers["Agent-Nonce"], headers["Agent-Time"])  # the hub signs its refusal
        return (*LIMITED[:2], signed, LIMITED[2])

    with monkeypatch.context() as patched:
        patched.setattr(hub, "handle", lost)
        failed = tool.run("task", "capture", "--wg", wg, "--title", "Pay", "--new-topic", "Payments")[1]
    assert (failed["hub_error"], "task_id" in failed, hub.tasks) == ("rate_limited", False, {}), failed
    topic = failed["topic_id"]
    org = next(ref for ref, found in hub.orgs.items() if found.log.state.default_wg == wg)
    written = tool.run("topic", "create", "--org", org, "--name", "Payments", "--topic", topic)[1]
    assert written["topic_id"] == topic, written
    captured = tool.run("task", "capture", "--wg", wg, "--title", "Pay", "--topic", topic)[1]
    assert captured["task_id"] in hub.tasks, captured
    topics = tool.run("topic", "list", "--org", org)[1]["topics"]
    assert topics == [{"topic_id": topic, "name": "Payments"}]

    def unreachable(*_args: object) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    with monkeypatch.context() as patched:
        patched.setattr(tickets, "row_fields", unreachable)
        after = tool.run("task", "capture", "--wg", wg, "--title", "Docs", "--new-topic", "Docs")[1]
    assert after["error"] == "hub_unreachable"
    assert after["task_id"] in hub.tasks
    named = {row["topic_id"] for row in tool.run("topic", "list", "--org", org)[1]["topics"]}
    assert after["topic_id"] in named
    # a topic that was not written is not named: a name refused before any request, and a verified refusal
    invalid = tool.run("task", "capture", "--wg", wg, "--title", "X", "--new-topic", "x" * 500)[1]
    assert (invalid["error"], "topic_id" in invalid) == ("invalid_argument", False), invalid
    hub.hooks[("POST", "/v1/events")] = refused(1, (403, {"error": "forbidden"}))
    forbidden = tool.run("task", "capture", "--wg", wg, "--title", "X", "--new-topic", "Ops")[1]
    assert (forbidden["hub_error"], "topic_id" in forbidden) == ("forbidden", False), forbidden
    assert {row["topic_id"] for row in tool.run("topic", "list", "--org", org)[1]["topics"]} == named


def test_a_malformed_task_id_is_refused_before_anything_is_written(tool: Tool, hub: HubFake, account: User) -> None:
    """`--id` is checked like every argument before the first write: an admin's workgroup without a device gets no
    device assigned (`tasks.ensure_device`) for a creation that is refused anyway."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    refused_id = tool.run("task", "create", "--wg", wg, "--text", "Fix", "--id", "x")[1]
    assert refused_id["error"] == "invalid_argument"
    assert not hub.orgs[org].log.state.assigned(device, wg)
    assert hub.tasks == {}
    created = tool.run("task", "create", "--wg", wg, "--text", "Fix", "--id", uuid7())[1]
    assert created.get("assigned_device") == device, created
