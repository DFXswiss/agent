"""U-HUB-pulls (PR-2279): the job `pulls.page_link` (`agent_hub.pulls.page_link`) puts the address of a pull request's
page first in the text of a pull request opened or edited on GitHub itself - from the text of the delivery, never a
read; one write when the line is not first, none when it is (so its own `edited` delivery writes nothing again); none
while the switch `pull_page_link` is off; the write path of the coordination executor with the operation `pull.text`,
which sends exactly the field `body`."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import Target
from agent_hub.dfx_app import identity
from agent_hub.dfx_app.provider import DfxAppError, ScopedClient
from agent_hub.features import PULL_PAGE_LINK, Switches
from agent_hub.pulls import jobs, page_link
from agent_hub.webhooks import relay
from agent_runner.github import pull_page

ORG = "0193002d-0000-7000-8000-0000000000aa"
REPO = "DFXswiss/agent"
ORIGIN = "https://agent.example.org"
LINE = f"{ORIGIN}/github/{REPO}/pull/12"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
EARLY = NOW - timedelta(seconds=page_link.SETTLE_SECONDS + 1)


def payload(
    action: str = "opened", body: str | None = "EN:\nOne.", number: int = 12, repo: str = REPO
) -> dict[str, Any]:
    return {"action": action, "pull_request": {"number": number, "body": body}, "repository": {"full_name": repo}}


class Pool:
    """A pool double: every statement answers `rows` (the listed, coordinated repositories of the name)."""

    def __init__(self, rows: list[tuple[str, str]]) -> None:
        self.rows = rows
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        pool = self

        class Connection:
            @contextlib.contextmanager
            def transaction(self) -> Iterator[None]:
                yield

            def execute(self, query: str, params: tuple[Any, ...]) -> Any:
                pool.statements.append((query, params))
                return SimpleNamespace(fetchall=lambda: list(pool.rows))

        yield Connection()


class Writer:
    """The coordination writer double: acting for `ORG`, its scope known; records each text."""

    def __init__(self, *, acting: bool = True, permits: bool = True, outcome: str = machine.DONE_WRITE) -> None:
        self.acting, self._permits, self.outcome = acting, permits, outcome
        self.texts: list[tuple[Target, str]] = []

    def available(self) -> bool:
        return self.acting

    def known(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({ORG}) if self.acting else frozenset()

    def permits(self, org: str, repo: str) -> bool:
        return self._permits

    def text(self, target: Target, body: str) -> str:
        self.texts.append((target, body))
        return self.outcome


def noted(pending: page_link.Pending, *deliveries: tuple[dict[str, Any], int, datetime]) -> None:
    pending.switch(True)
    for found, seq, at in deliveries:
        pending.note("pull_request", found, seq, at)


def run(pending: page_link.Pending, writer: Writer, rows: list[tuple[str, str]] | None = None) -> dict[str, int]:
    pool = Pool([(ORG, REPO)] if rows is None else rows)
    return page_link.run_pass(pool, NOW, writer, on=True, origin=ORIGIN, pending=pending)


def test_an_opened_pull_request_without_the_line_gets_it_in_one_write() -> None:
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload(), 5, EARLY))
    assert run(pending, writer) == {page_link.WRITTEN: 1}
    assert writer.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\nEN:\nOne.")]
    assert len(pending) == 0


def test_an_edit_whose_first_line_is_the_address_writes_nothing() -> None:
    """The job's own write comes back as an `edited` delivery with the line first: nothing loops."""
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload("edited", f"{LINE}\n\nEN:\nOne."), 6, EARLY))
    assert run(pending, writer) == {page_link.PRESENT: 1}
    assert writer.texts == []


def test_an_edit_without_the_line_gets_it_back() -> None:
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload("edited", "EN:\nChanged."), 7, EARLY))
    assert run(pending, writer) == {page_link.WRITTEN: 1}
    assert writer.texts[0][1] == f"{LINE}\n\nEN:\nChanged."


def test_the_newest_delivery_of_a_pull_request_is_judged_after_it_settled() -> None:
    """The runner's own second write (an `edited` with the line) replaces the `opened` before it is judged; a delivery
    younger than `SETTLE_SECONDS` waits."""
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload(), 5, EARLY), (payload("edited", f"{LINE}\n\nEN:\nOne."), 6, EARLY))
    noted(pending, (payload(), 4, EARLY))  # an older delivery changes nothing
    noted(pending, (payload(number=13), 8, NOW))
    assert run(pending, writer) == {page_link.PRESENT: 1}
    assert len(pending) == 1  # number 13 waits for the next pass


def test_nothing_is_written_outside_the_coordinated_repositories_or_without_the_writer() -> None:
    for rows, writer, outcome in (
        ([], Writer(), page_link.NOT_COORDINATED),
        ([("0193002d-0000-7000-8000-0000000000bb", REPO)], Writer(), page_link.NOT_COORDINATED),
        ([(ORG, REPO)], Writer(acting=False), page_link.NO_WRITER),
        ([(ORG, REPO)], Writer(permits=False), "refused:not_found"),
        ([(ORG, REPO)], Writer(outcome="refused:http_403"), "refused:http_403"),
    ):
        pending = page_link.Pending()
        noted(pending, (payload(), 5, EARLY))
        assert run(pending, writer, rows) == {outcome: 1}, outcome
        assert len(writer.texts) == (1 if outcome.startswith("refused:http") else 0)


def test_the_address_names_the_repository_as_the_hub_keeps_it() -> None:
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload(repo="dfxswiss/AGENT"), 5, EARLY))
    run(pending, writer)
    assert writer.texts[0][0].repo == REPO
    assert writer.texts[0][1].startswith(LINE)


def test_off_nothing_is_noted_and_the_pass_drops_what_was_noted() -> None:
    pending, writer = page_link.Pending(), Writer()
    noted(pending, (payload(), 5, EARLY))
    assert page_link.run_pass(Pool([(ORG, REPO)]), NOW, writer, on=False, origin=ORIGIN, pending=pending) == {}
    assert len(pending) == 0
    assert writer.texts == []
    assert not pending.note("pull_request", payload(), 6, EARLY)  # switched off: nothing is noted


def test_only_opened_and_edited_deliveries_of_a_pull_request_are_noted() -> None:
    assert page_link.noted_of("pull_request", payload(), 1, NOW) == page_link.Noted(REPO, 12, "EN:\nOne.", 1, NOW)
    assert page_link.noted_of("pull_request", payload(body=None), 1, NOW) == page_link.Noted(REPO, 12, "", 1, NOW)
    for event, found in (
        ("pull_request", payload("synchronize")),
        ("issues", payload()),
        ("pull_request", payload(number=0)),
        (
            "pull_request",
            {"action": "opened", "pull_request": {"number": 1, "body": 5}, "repository": {"full_name": REPO}},
        ),
        ("pull_request", {"action": "opened", "pull_request": {"number": 1}, "repository": {}}),
    ):
        assert page_link.noted_of(event, found, 1, NOW) is None


def test_the_bound_of_the_noted_pull_requests_is_counted() -> None:
    pending = page_link.Pending(limit=1)
    noted(pending, (payload(), 1, EARLY), (payload(number=13), 2, EARLY))
    assert (len(pending), pending.left_out) == (1, 1)


def test_a_failure_of_one_pull_request_is_counted_and_the_pass_goes_on() -> None:
    class Broken(Writer):
        def text(self, target: Target, body: str) -> str:
            raise RuntimeError("x")

    pending = page_link.Pending()
    noted(pending, (payload(), 5, EARLY), (payload(number=13), 6, EARLY))
    assert run(pending, Broken()) == {"failed": 2}


@pytest.mark.parametrize(
    "body",
    [None, "", "EN:\nOne.", f"{LINE}\n\nEN:\nOne.", f"{LINE}\r\n{LINE}\n\nx", "\nx", f"x\n{LINE}", f"{LINE} \n"],
)
def test_the_twins_of_the_device_put_the_line_first_alike(body: str | None) -> None:
    assert page_link.put_first(body, LINE) == pull_page.put_first(body, LINE)
    assert page_link.first(body, LINE) == pull_page.first(body, LINE)


def test_the_job_is_registered_and_reads_the_switch_and_the_public_address() -> None:
    assert ("pulls.page_link", page_link.INTERVAL_SECONDS) in [(job.name, job.interval_seconds) for job in jobs.JOBS]
    pending = page_link.PENDING
    pending.switch(True)
    pending.note("pull_request", payload(), 5, EARLY)
    context = SimpleNamespace(
        pool=Pool([]),
        clock=lambda: NOW,
        config=SimpleNamespace(features=Switches("local"), public=SimpleNamespace(origin=ORIGIN)),
    )
    assert page_link.run_job(context) == {}
    assert len(pending) == 0  # off: dropped
    context.config.features = Switches("local", frozenset({PULL_PAGE_LINK}))
    pending.switch(True)
    pending.note("pull_request", payload(), 5, EARLY)
    assert page_link.run_job(context) == {page_link.NO_WRITER: 1}
    pending.switch(False)


def test_the_relay_notes_a_delivery_only_while_the_switch_is_on() -> None:
    stored = SimpleNamespace(event="pull_request", seq=9, received_at=EARLY)
    on = SimpleNamespace(config=SimpleNamespace(features=Switches("local", frozenset({PULL_PAGE_LINK}))))
    relay._page_switch(on)
    relay._note(stored, payload())  # type: ignore[arg-type]
    assert len(page_link.PENDING) == 1
    relay._page_switch(SimpleNamespace())  # a context without switches: off
    assert len(page_link.PENDING) == 0
    relay._note(stored, payload())  # type: ignore[arg-type]
    assert len(page_link.PENDING) == 0
    relay._note(stored, None)  # type: ignore[arg-type]  # a failure never reaches the step


class Source:
    """A provider double of `TextWriter`: its scoped client answers `status`, or the provider refuses with `error`."""

    def __init__(self, status: int = 200, error: DfxAppError | None = None, at: str = "request") -> None:
        self.status, self.error, self.at = status, error, at
        self.sent: list[tuple[str, str, Any]] = []

    def role(self, name: str) -> Any:
        assert name == "coordinator"
        return self

    def client(self, operation: str, repo: str, *, tenant: str) -> Any:
        assert operation == page_link.OPERATION
        if self.error is not None and self.at == "client":
            raise self.error
        return self

    def request(self, method: str, path: str, *, json: Any) -> Any:
        if self.error is not None and self.at == "request":
            raise self.error
        self.sent.append((method, path, json))
        return SimpleNamespace(status=self.status)


@pytest.mark.parametrize(
    ("source", "outcome"),
    [
        (Source(), machine.DONE_WRITE),
        (Source(422), "refused:http_422"),
        (Source(502), "unclear:http_502"),
        (Source(error=DfxAppError("timeout")), "unclear:timeout"),
        (Source(error=DfxAppError("rate_limited", 429)), "refused:http_429"),
        (Source(error=DfxAppError("not_granted", 422), at="client"), "refused:not_granted"),
        (None, "refused:no_provider"),
    ],
)
def test_the_text_writer_sends_one_patch_of_the_body(source: Source | None, outcome: str) -> None:
    writer = page_link.TextWriter(source=lambda: source)  # type: ignore[arg-type,return-value]
    assert writer.text(Target(repo=REPO, number=12, org=ORG), "x") == outcome
    if outcome == machine.DONE_WRITE and source is not None:
        assert source.sent == [("PATCH", f"/repos/{REPO}/pulls/12", {"body": "x"})]


def test_the_operation_pull_text_sends_only_the_body_of_one_pull_request() -> None:
    operation = identity.load().operations["pull.text"]
    assert (operation.role, dict(operation.permissions)) == (
        "coordinator",
        {"metadata": "read", "pull_requests": "write"},
    )
    client = ScopedClient(SimpleNamespace(approval_names=frozenset()), operation, REPO, None, None)  # type: ignore[arg-type]
    client._check_write("PATCH", "pulls/12", {"body": "x"})
    for method, rest, body in (
        ("PATCH", "pulls/12", {"body": "x", "state": "closed"}),
        ("PATCH", "pulls/12", {"state": "closed"}),
        ("PATCH", "pulls/12", {"body": 5}),
        ("PATCH", "pulls/12", None),
    ):
        with pytest.raises(DfxAppError, match="body_refused"):
            client._check_write(method, rest, body)
    for method, rest in (("PUT", "pulls/12/merge"), ("PATCH", "issues/12"), ("POST", "pulls/12")):
        with pytest.raises(DfxAppError, match="path_refused"):
            client._check_write(method, rest, {"body": "x"})
