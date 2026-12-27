"""U-RUN-github (third owner finding on DFXswiss/agent#1145): why the platform refused the label `ci` on #1128 at
12:43Z, and that every refusal names its reason.

#1128 at 12:43Z: its only Review 1 comment (11:07Z) named head `da53a7d7`; the head was `7edd75a3`, a markdown-only
commit after it that the Review 2 comment of 11:38Z named. The facts of the label (`label_ci.read_facts`) count only a
Review 1 comment that names the current head - as the gate `ci-after-review-1.yml` does, which would have started
nothing for the label either -, so the hub refused `label_forbidden`. The task saw a bare `params_invalid` without a
message: the hub answers a refusal with its code only, the runner added no sentence, and a guest without the change
ADR-983 gets `label_forbidden` named `params_invalid`. Now the refusal names the missing fact (the current head and the
heads the Review 1 comments name), and a Review 1 comment of the current head lets `ci` through."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.github import label_ci
from agent_runner.github.client import GitHubError
from agent_runner.operations.failures import HUB_REASONS, hub_reason
from agent_runner.operations.pipeline import Pipeline
from agent_runner.subagents import guest_features

from ..operations.kit import OKit
from .conftest import REPO
from .conftest import GitHub as Double
from .test_pipeline import pipeline_run

HEAD = "7edd75a32a4eac122b8f54022bf50d173cbee664"
"""The head of #1128 at 12:43Z: a markdown-only commit after the reviewed one."""
REVIEWED = "da53a7d7d0e5bdcf75279daf32f1993ff9e0a23d"
"""The head the only Review 1 comment of #1128 named at 12:43Z."""


def comment(head: str, *, second: bool = False, comment_id: int = 1) -> dict[str, Any]:
    """A review comment as the platform App posted those of #1128 (schema v2, the review session's model in the
    title and in the lanes)."""
    lanes = ["conformity-b", "logic-b"] if second else ["conformity-a", "logic-a"]
    data = {
        "schema": "a38-review/v2",
        "head": head,
        "passes": 2,
        "defects": 0,
        "lanes": [
            {"id": lane, "result": "pass", "provider": "Anthropic", "model": "Claude Opus 5.5", "model_number": "m"}
            for lane in lanes
        ],
    }
    title = "Second review with Claude Fable 5.2" if second else "First review with Claude Opus 5.5"
    block = json.dumps(data, separators=(",", ":"))
    body = f"EN:\n{title}\nReady.\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"
    return {"id": comment_id, "body": body, "user": {"login": "dfx-agent[bot]", "type": "Bot", "id": 9}}


class Client:
    def __init__(self, comments: list[dict[str, Any]] | None, labels: tuple[str, ...] = ()) -> None:
        self.comments = comments
        self.labels = labels

    async def request(self, method: str, path: str, **_kw: Any) -> Any:
        return SimpleNamespace(data={"head": {"sha": HEAD}, "labels": [{"name": name} for name in self.labels]})

    async def items(self, path: str, max_pages: int) -> list[Any]:
        if self.comments is None:
            raise GitHubError("server_error", status=502)
        return self.comments


def read(client: Client) -> label_ci.Facts:
    return asyncio.run(label_ci.read_facts(client, REPO, 1128, "github.update_pull_request"))  # type: ignore[arg-type]


AT_1243 = [comment(REVIEWED), comment(HEAD, second=True, comment_id=2)]
"""The review comments of #1128 at 12:43Z: Review 1 of `da53a7d7` (11:07Z) and Review 2 of `7edd75a3` (11:38Z)."""


def test_the_refusal_of_1128_at_1243_names_the_missing_review_1_of_the_current_head() -> None:
    facts = read(Client(AT_1243))
    # the hub refused on it
    assert facts.registration() == {"requested": True, "present": False, "review1": False, "person": False}
    assert facts.detail() == {"head": HEAD, "reviewed": [REVIEWED], "unwritable": False}  # Review 2 is no Review 1
    text = label_ci.message("github.update_pull_request", facts.registration(), facts.detail(), REPO, 1128)
    assert text.startswith(
        f"Label ci not added: no defect-free Review 1 comment names the current head {HEAD[:12]} of pull request"
        f" {REPO}#1128; the defect-free Review 1 comments name {REVIEWED[:12]}. Post Review 1 for the current head."
    )
    assert "ADR-983" in text
    assert text.isascii()
    assert len(text) <= 1024


def test_a_review_1_comment_of_the_current_head_lets_ci_through() -> None:
    """The task's own draft with a defect-free Review 1 on its current head (#1128 after 12:51Z) gets `ci`: the facts
    name it, and the hub accepts them (`hub/operations/test_labels.py`)."""
    facts = read(Client([*AT_1243, comment(HEAD, comment_id=3)]))
    assert facts.registration() == {"requested": True, "present": False, "review1": True, "person": False}
    assert facts.detail() == {"head": HEAD, "reviewed": [REVIEWED, HEAD], "unwritable": False}


def person(head: str, login: str, comment_id: int) -> dict[str, Any]:
    """A Review 1 comment a person posted (a contributor through a fork has the association CONTRIBUTOR)."""
    found = comment(head, comment_id=comment_id)
    return {**found, "user": {"login": login, "type": "User", "id": comment_id}, "author_association": "CONTRIBUTOR"}


class Permissions(Client):
    """The comments, and the poster's permission at GitHub: `writers` may write, everybody else may only read."""

    def __init__(self, comments: list[dict[str, Any]], writers: tuple[str, ...] = ()) -> None:
        super().__init__(comments)
        self.writers = writers

    async def request(self, method: str, path: str, **_kw: Any) -> Any:
        if "/collaborators/" in path:
            login = path.split("/collaborators/")[1].split("/", maxsplit=1)[0]
            return SimpleNamespace(data={"permission": "write" if login in self.writers else "read"})
        return await super().request(method, path)


def test_a_review_1_of_the_current_head_by_a_poster_without_write_access_is_named_as_such() -> None:
    """Review 2 of #1145 at d8af2d57: a defect-free Review 1 of the current head whose poster may not write (a
    contributor through a fork) was named among the heads the Review 1 comments name, so the refusal said that none
    names the current head, named that very head, and asked for a Review 1 of it - which `review_once` now refuses as a
    repetition. Now the refusal says that its poster has no write access."""
    alone = [person(HEAD, "forker", 4)]
    for comments, reviewed in ((alone, []), ([comment(REVIEWED), *alone], [REVIEWED])):
        facts = read(Permissions(comments))
        assert facts.registration() == {"requested": True, "present": False, "review1": False, "person": False}
        assert facts.detail() == {"head": HEAD, "reviewed": reviewed, "unwritable": True}
        text = label_ci.message("github.update_pull_request", facts.registration(), facts.detail(), REPO, 1128)
        assert text.startswith(
            f"Label ci not added: a defect-free Review 1 comment names the current head {HEAD[:12]} of pull request"
            f" {REPO}#1128, but its poster has no write access to the repository {REPO};"
        )
        assert "Post Review 1" not in text
        assert f"comments name {HEAD[:12]}" not in text


def test_a_review_1_of_the_current_head_by_a_writer_counts_after_one_by_a_poster_without_write_access() -> None:
    facts = read(Permissions([person(HEAD, "forker", 4), person(HEAD, "maintainer", 5)], writers=("maintainer",)))
    assert facts.registration() == {"requested": True, "present": False, "review1": True, "person": False}
    assert facts.detail() == {"head": HEAD, "reviewed": [HEAD], "unwritable": True}


@pytest.mark.parametrize(
    ("op_type", "facts", "detail", "reason"),
    [
        ("github.update_pull_request", {"present": None}, {}, "could not be read at GitHub, so its labels"),
        ("github.update_pull_request", {"present": False, "review1": None}, {"head": HEAD}, "comments of pull request"),
        ("github.update_pull_request", {"present": False, "review1": False}, {}, "current head of pull request"),
        ("github.update_pull_request", {"present": False, "review1": False}, {"head": HEAD, "reviewed": []}, "has no"),
        ("github.update_issue", {"present": False, "review1": False}, {}, "never adds ci to an issue"),
        ("github.create_issue", {"present": False, "review1": False}, None, f"a new issue in {REPO} never gets ci"),
        ("web.request", {"present": None, "review1": False}, None, "a web request never adds the label ci"),
    ],
)
def test_every_refusal_of_the_label_names_its_reason(
    op_type: str, facts: dict[str, Any], detail: dict[str, Any] | None, reason: str
) -> None:
    text = label_ci.message(op_type, {"requested": True, **facts}, detail, REPO, 1128)
    assert text.startswith("Label ci not added: ")
    assert reason in text


@pytest.mark.parametrize(
    ("body", "sentence"),
    [('["waits-for:dev-one"]', label_ci.PERSON_REFUSED), ('["ci"]', "Label ci not added: a web request never adds")],
)
def test_the_refusal_of_a_web_request_names_the_label_it_sends(body: str, sentence: str) -> None:
    """A web request notes no facts of its labels in its pre-check, so the refusal reads them from its parameters."""
    params = {"url": f"https://api.github.com/repos/{REPO}/issues/1/labels", "method": "POST", "body": body}
    op = cast(Any, SimpleNamespace(type="web.request", params=params, checked={}))
    decision = cast(Any, SimpleNamespace(state="rejected", error_code="label_forbidden"))
    error = Pipeline._refusal(cast(Any, None), op, decision)
    assert error["code"] == "label_forbidden"
    assert error["message"].startswith(sentence)


def test_a_new_issue_names_no_number() -> None:
    """Review 1 of #1145 at 3178c4b4: a new issue has no number yet - the message named `#None`."""
    text = label_ci.message(
        "github.create_issue", {"requested": True, "present": False, "review1": False}, None, REPO, None
    )
    assert "#None" not in text
    assert f"a new issue in {REPO} never gets ci" in text
    update = label_ci.message(
        "github.update_issue", {"requested": True, "present": False, "review1": False}, {}, REPO, 7
    )
    assert f"issue {REPO}#7 does not carry ci" in update


def test_comments_that_do_not_read_leave_the_reason_unknown() -> None:
    facts = read(Client(None))
    assert facts.registration() == {"requested": True, "present": False, "review1": None, "person": False}
    assert facts.detail() == {"head": HEAD, "reviewed": None, "unwritable": False}


def test_every_refusal_of_the_hub_names_its_reason() -> None:
    """The hub answers a refusal with its code only; the runner names the reason (`failures.hub_reason`)."""
    for code in HUB_REASONS:
        assert hub_reason("github.comment", "denied", code)
    missing = hub_reason("github.update_pull_request", "rejected", "params_invalid")
    assert "names no facts of the label ci" in missing
    assert "names no facts of the review comments" in hub_reason("github.comment", "rejected", "params_invalid")
    assert hub_reason("task.set_title", "rejected", "params_invalid") == (
        "The hub rejected this task.set_title with the code params_invalid; nothing was done."
    )


def test_through_the_pipeline_the_refusal_of_1128_names_its_reason(store_dsn: str, github: Double) -> None:
    """The #1128 situation through the pipeline and the GitHub double: a Review 1 comment of an older head; the hub
    refuses `label_forbidden`, and the answer to the session names why - also for a guest without the change ADR-983,
    which gets the code `params_invalid` with the same sentence instead of a bare code."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 3}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            head = repo.head_of(repo.pulls[1])
            assert head is not None
            world.add_comment(repo, 1, comment(REVIEWED)["body"], "octo-user")
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "label_forbidden"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["ci"]})
        assert (op.state, op.error_code) == ("rejected", "label_forbidden")
        assert op.answer is not None
        error = op.answer["error"]
        assert error["message"].startswith(
            f"Label ci not added: no defect-free Review 1 comment names the current head {head[:12]} of pull request"
            f" {REPO}#1; the defect-free Review 1 comments name {REVIEWED[:12]}."
        )
        older = guest_features.without_label_codes(op.answer)["error"]
        assert older == {**error, "code": "params_invalid"}

    pipeline_run(store_dsn, github, body)


@pytest.mark.parametrize(
    ("decision", "named"),
    [
        (
            {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": "label_ci"}},
            "does not send the registration field label_ci (runner_outdated)",
        ),
        ({"state": "rejected", "error_code": "runner_outdated"}, "does not send what the hub needs to judge it"),
    ],
)
def test_through_the_pipeline_runner_outdated_names_the_missing_field(
    store_dsn: str, github: Double, decision: dict[str, Any], named: str
) -> None:
    """The hub's compatibility window (`agent_hub.compat`): the hub answers `runner_outdated` with the field it needs
    (`runner_outdated.needs`) to a runner that knows the code; the pipeline passes it to the sentence
    (`failures.hub_reason`, `needs=`), and a guest without the change RUNNER-OUTDATED reads `params_invalid` with the
    same sentence."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 3}}
        sid = await kit.session()
        kit.hub.decisions.append(dict(decision))
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["bug"]})
        assert (op.state, op.error_code) == ("rejected", "runner_outdated")
        assert op.answer is not None
        error = op.answer["error"]
        assert error["code"] == "runner_outdated"
        assert named in error["message"]
        assert "the device needs the runner of the hub's release" in error["message"]
        assert guest_features.without_outdated_codes(op.answer)["error"] == {**error, "code": "params_invalid"}

    pipeline_run(store_dsn, github, body)


def test_through_the_pipeline_a_registration_the_hub_refuses_without_facts_names_why(
    store_dsn: str, github: Double
) -> None:
    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 3}}
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["bug"]})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert op.answer is not None
        assert "names no facts of the label ci" in op.answer["error"]["message"]

    pipeline_run(store_dsn, github, body)
