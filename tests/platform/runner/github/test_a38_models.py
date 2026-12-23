"""U-RUN-github A38 review record models (KONZEPT E-80): a review record names the model its review session ran with -
provider, label and model ID of a subagent session of the task as the hub records it - and only those verified texts
pass the name rule (ADR-657), only in the record's title, lane and machine-block lines; a session ID, a placeholder or a
model the task's subagents did not run with is refused; an unreadable hub refuses. Also the bypass of a marker inside
code (KONZEPT E-80): the gate reads markers as the guard does, from the raw text."""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest

from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END, render_review_record
from agent_cli.local_ci import BEGIN_MARK, END_MARK
from agent_runner.github import a38_models, text_gate, text_rules, vendor_names
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.queries import device_api

from ..credentials.identity_kit import TASK
from ..credentials.kit import Env
from .test_a38 import HEAD, REPO, GitHub, context_for, with_github
from .test_executors import precheck_request
from .test_text_gate import REPO as GATE_REPO
from .test_text_gate import GitHub as GateGitHub
from .test_text_gate import with_github as with_gate_github

OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-2"
SESSION = "01a2669f-b3df-7280-b9e7-1f016756f08b"


def lanes_of(model: dict[str, str], ids: tuple[str, str]) -> list[dict[str, Any]]:
    return [
        {"id": lane, "result": "pass", "status": "complete", **model, "prompt": "Review this in full."} for lane in ids
    ]


def record(model: dict[str, str], *, second: bool = False, head: str = HEAD) -> str:
    """A review record in the guard's v2 shape whose lanes and titles name `model` (provider, model, model_number)."""
    ids = ("conformity-b", "logic-b") if second else ("conformity-a", "logic-a")
    payload: dict[str, Any] = {
        "schema": "a38-review/v2",
        "head": head,
        "passes": 1 if second else 2,
        "defects": 0,
        "set_aside": "none",
        "lanes": lanes_of(model, ids),
    }
    if second:
        payload["blocks_merge"] = False
    title = model["model"]
    visible = (
        f"EN:\nSecond review with {title}\nNo defects.\n\nDE:\nZweiter Review mit {title}\nKeine Mängel.\n\n"
        if second
        else f"EN:\nFirst review with {title}\nReady after 2 review passes.\nThe change is covered.\n\n"
        f"DE:\nErster Review mit {title}\nBereit nach 2 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n\n"
    )
    return (
        visible
        + "<details>\n<summary>Details</summary>\n\n"
        + render_review_record(copy.deepcopy(payload), rules_bound=False)
        + f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload, separators=(',', ':'))}\n```\n{REVIEW_END}\n\n</details>"
    )


def real(model: str) -> dict[str, str]:
    found = a38_models.expected(model)
    assert found is not None
    return found


SESSION_MODEL = {"provider": "agent", "model": f"Review session {SESSION}", "model_number": SESSION}
"""The fields the platform prescribed before KONZEPT E-80 (the trigger's): a session, not a model."""


# the verdict (pure)


def test_the_catalog_names_the_real_models() -> None:
    assert real(OPUS) == {"provider": "Anthropic", "model": "Claude Opus 5.5", "model_number": OPUS}
    assert real(FABLE) == {"provider": "Anthropic", "model": "Claude Fable 5.2", "model_number": FABLE}
    assert a38_models.provider_of("deepseek/deepseek-v4-pro") == "DeepSeek"
    assert a38_models.provider_of("other-model") is None
    assert a38_models.expected("other-model") is None
    assert a38_models.expected("claude-unknown-9") is None


def test_a_record_with_the_model_its_session_ran_with_passes() -> None:
    reasons, permitted = a38_models.verdict(record(real(OPUS)), [OPUS, FABLE])
    assert reasons == []
    assert permitted == sorted(["Anthropic", "Claude Opus 5.5", OPUS])
    reasons, permitted = a38_models.verdict(record(real(FABLE), second=True), [FABLE])
    assert (reasons, permitted) == ([], sorted(["Anthropic", "Claude Fable 5.2", FABLE]))


@pytest.mark.parametrize(
    ("model", "ran", "expected"),
    [
        (SESSION_MODEL, [OPUS], f"model number '{SESSION}' is no model a subagent session of this task ran with"),
        (real(OPUS), [FABLE], "model number 'claude-opus-5-5' is no model a subagent session of this task ran with"),
        (real(OPUS), [], "ran with (none recorded)"),
        ({**real(OPUS), "model": "Claude Opus 5"}, [OPUS], "model must be 'Claude Opus 5.5'"),
        ({**real(OPUS), "provider": "agent"}, [OPUS], "provider must be 'Anthropic'"),
        ({**real(OPUS), "model": f"Review session {SESSION}"}, [OPUS], "model must be 'Claude Opus 5.5'"),
        (
            {"provider": "Acme", "model": "Model X", "model_number": "model-x-1"},
            ["model-x-1"],
            "model 'model-x-1' has no label in the model catalog or no provider",
        ),
    ],
)
def test_a_record_that_does_not_name_the_real_model_is_refused(
    model: dict[str, str], ran: list[str], expected: str
) -> None:
    reasons, permitted = a38_models.verdict(record(model), ran)
    assert len(reasons) == 2  # each pass lane
    assert expected in reasons[0]
    assert reasons[0].startswith("lane conformity-a: ")
    assert permitted == []


def test_lanes_without_a_model_and_n_a_lanes() -> None:
    body = record(real(OPUS))
    payload = json.loads(body.split("```json\n")[-1].split("\n```")[0])
    payload["lanes"][1] = {"id": "logic-a", "result": "n_a", "evidence": "x"}
    del payload["lanes"][0]["model_number"]
    payload["lanes"].append("not a lane")
    changed = body.split(REVIEW_BEGIN)[0] + f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{REVIEW_END}"
    reasons, _ = a38_models.verdict(changed, [OPUS])
    assert reasons == [
        f"lane conformity-a: model number 'None' is no model a subagent session of this task ran with ({OPUS})"
    ]
    no_lanes = f'{REVIEW_BEGIN}\n```json\n{{"lanes": 3}}\n```\n{REVIEW_END}'
    assert a38_models.verdict(no_lanes, [OPUS]) == ([], [])
    # a block that does not parse is the guard's: its parser refuses it with its own reason
    assert a38_models.verdict("First review with Claude Opus 5.5", [OPUS]) == ([], [])


def test_the_data_carries_the_verified_texts() -> None:
    assert a38_models.permitted_of({a38_models.DATA_KEY: ["a", 3, "b"]}) == ["a", "b"]
    assert a38_models.permitted_of({a38_models.DATA_KEY: "a"}) == []
    assert a38_models.permitted_of({}) == []


# the hub's record of the task's sessions


def hub_answer(*sessions: tuple[str, int, object], task_id: str = TASK) -> dict[str, Any]:
    return {
        "task": {"task_id": task_id},
        "sessions": [{"session_id": sid, "depth": depth, "model_id": model} for sid, depth, model in sessions],
    }


MAIN = "01a26690-3300-7691-9967-3b7f47b5e193"
CHILD = "01a2669f-b3df-7280-b9e7-1f016756f08b"
OTHER = "01a266bc-f488-7612-8cef-9849a74402e7"


def answering(monkeypatch: pytest.MonkeyPatch, answer: object) -> list[str]:
    asked: list[str] = []

    async def get(_context: Any, target: str) -> object:
        asked.append(target)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(device_api, "_get", get)
    return asked


def test_the_hub_names_the_models_of_the_subagent_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = answering(
        monkeypatch,
        hub_answer((MAIN, 0, OPUS), (CHILD, 1, OPUS), (OTHER, 1, FABLE), ("bad", 1, OPUS), (MAIN, 2, None)),
    )
    found = asyncio.run(device_api.session_models(None, TASK))
    assert found == {CHILD: OPUS, OTHER: FABLE}
    assert asked == [f"/v1/device/tasks/{TASK}"]


@pytest.mark.parametrize(
    "answer",
    [None, {"task": {"task_id": OTHER}, "sessions": []}, {"task": {"task_id": TASK}}, {"sessions": []}],
)
def test_an_answer_without_the_task_or_its_sessions_is_invalid(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    answering(monkeypatch, answer)
    with pytest.raises(type(device_api.HUB_INVALID)) as failed:
        asyncio.run(device_api.session_models(None, TASK))
    assert failed.value is device_api.HUB_INVALID


def test_the_newest_subagent_of_a_long_task_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    # the hub lists the sessions oldest first: a subagent after the hundredth session keeps its model (Review 2, 1)
    old = [(f"01a26690-0000-7000-8000-{n:012d}", 1, OPUS) for n in range(device_api.MAX_SESSIONS + 5)]
    answering(monkeypatch, hub_answer(*old, (OTHER, 1, FABLE)))
    found = asyncio.run(device_api.session_models(None, TASK))
    assert found[OTHER] == FABLE
    assert len(found) == device_api.MAX_SESSIONS + 6


def test_a_non_mapping_session_row_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, {"task": {"task_id": TASK}, "sessions": ["x", {"session_id": CHILD, "depth": 1}]})
    assert asyncio.run(device_api.session_models(None, TASK)) == {}


# the pre-check of `github.comment`


def comment(body: str, **extra: Any) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "body": body, **extra}


def test_the_pre_check_lets_the_verified_model_through_and_hands_it_on(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, hub_answer((MAIN, 0, OPUS), (CHILD, 1, OPUS)))

    async def body(env: Env) -> None:
        request = precheck_request(env, "github.comment", comment(record(real(OPUS)), a38_review=True))
        assert await text_gate.review_models(request) == frozenset({"Anthropic", "Claude Opus 5.5", OPUS})
        text_gate.vendor_free(request, frozenset({"Anthropic", "Claude Opus 5.5", OPUS}))
        with pytest.raises(CheckFailed) as unverified:
            text_gate.vendor_free(request)
        assert "vendor_names=ai_name" in str(unverified.value.message)

    with_github(store_dsn, GitHub(), body)


def test_the_pre_check_refuses_a_session_id_as_the_model(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, hub_answer((MAIN, 0, OPUS), (CHILD, 1, OPUS)))

    async def body(env: Env) -> None:
        for text in (record(SESSION_MODEL), record(real(FABLE))):
            request = precheck_request(env, "github.comment", comment(text, a38_review=True))
            with pytest.raises(CheckFailed) as failed:
                await text_gate.checked(request)
            assert (failed.value.code, failed.value.pointers) == ("params_invalid", ["/params/body"])
            assert str(failed.value.message).startswith(a38_models.MESSAGE)

    with_github(store_dsn, GitHub(), body)


ASTRA = "gpt-6.3-astra"
OTHER_HEAD = "d" * 40


def test_the_hub_names_the_handed_models_of_one_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1882 as amended on 2026-12-23: `handed_reviews` of the task's answer, for exactly the given head; none from
    a hub before the change, and an answer of another task is invalid."""
    answer = {
        **hub_answer((MAIN, 0, OPUS)),
        "handed_reviews": [
            {"head_sha": HEAD, "model_id": ASTRA},
            {"head_sha": OTHER_HEAD, "model_id": FABLE},
            {"head_sha": HEAD, "model_id": None},
            {"head_sha": HEAD},
            "x",
        ],
    }
    answering(monkeypatch, answer)
    # only well-formed items of exactly the head count; a malformed one is skipped, never taken as a model
    assert asyncio.run(device_api.handed_models(None, TASK, HEAD)) == [ASTRA]
    answering(monkeypatch, {**hub_answer((MAIN, 0, OPUS)), "handed_reviews": {"head_sha": HEAD}})
    assert asyncio.run(device_api.handed_models(None, TASK, HEAD)) == []
    answering(monkeypatch, answer)
    assert asyncio.run(device_api.handed_models(None, TASK, "e" * 40)) == []
    answering(monkeypatch, hub_answer((MAIN, 0, OPUS)))
    assert asyncio.run(device_api.handed_models(None, TASK, HEAD)) == []
    answering(monkeypatch, hub_answer(task_id=OTHER))
    with pytest.raises(type(device_api.HUB_INVALID)):
        asyncio.run(device_api.handed_models(None, TASK, HEAD))


def test_the_pre_check_takes_a_handed_model_only_for_its_head(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The record an isolated review task handed over to this task names a model no subagent session of this task ran
    with: the pre-check lets it through only for the head the hub attests it for (KONZEPT E-80 holds)."""
    answering(
        monkeypatch,
        {**hub_answer((MAIN, 0, OPUS), (CHILD, 1, OPUS)), "handed_reviews": [{"head_sha": HEAD, "model_id": ASTRA}]},
    )

    async def body(env: Env) -> None:
        handed = record(real(ASTRA), second=True)
        request = precheck_request(env, "github.comment", comment(handed, a38_review=True))
        assert await a38_models.checked(request, handed) == sorted({"OpenAI", "GPT-6.3 Astra", ASTRA})
        elsewhere = record(real(ASTRA), second=True, head=OTHER_HEAD)
        request = precheck_request(env, "github.comment", comment(elsewhere, a38_review=True))
        with pytest.raises(CheckFailed) as failed:
            await a38_models.checked(request, elsewhere)
        assert failed.value.code == "params_invalid"

    with_github(store_dsn, GitHub(), body)


def test_an_unreadable_hub_refuses(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, device_api.HUB_UNAVAILABLE)

    async def body(env: Env) -> None:
        request = precheck_request(env, "github.comment", comment(record(real(OPUS)), a38_review=True))
        with pytest.raises(CheckFailed) as failed:
            await text_gate.checked(request)
        assert (failed.value.code, failed.value.message) == ("upstream_error", a38_models.UNREADABLE)

    with_github(store_dsn, GitHub(), body)


def test_a_record_without_a_pass_lane_asks_the_hub_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = answering(monkeypatch, device_api.HUB_UNAVAILABLE)
    lanes = [{"id": lane, "result": "n_a", "evidence": "x"} for lane in ("conformity-a", "logic-a")]
    n_a = f"{REVIEW_BEGIN}\n```json\n{json.dumps({'lanes': lanes})}\n```\n{REVIEW_END}"

    async def body(env: Env) -> None:
        for text in (n_a, "First review with a broken block"):
            request = precheck_request(env, "github.comment", comment(text, a38_review=True))
            assert await a38_models.checked(request, text) == []
        assert asked == []

    with_github(store_dsn, GitHub(), body)


def test_other_texts_ask_the_hub_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = answering(monkeypatch, device_api.HUB_UNAVAILABLE)

    async def body(env: Env) -> None:
        for op_type, params in (
            ("github.comment", comment("Done.")),
            ("github.comment", {"repo": REPO, "number": 1}),
            ("github.update_pull_request", {"repo": REPO, "number": 1, "body": record(real(OPUS))}),
            ("github.comment", comment(f"Mixed.\n{BEGIN_MARK}\n{END_MARK}\n" + record(real(OPUS)))),
        ):
            assert await text_gate.review_models(precheck_request(env, op_type, params)) == frozenset()
        assert asked == []

    with_github(store_dsn, GitHub(), body)


# the name rule: only the verified texts, only where the record names its model


PERMITTED = frozenset({"Anthropic", "Claude Opus 5.5", OPUS})


def test_only_the_record_lines_are_let_through() -> None:
    text = record(real(OPUS))
    assert vendor_names.findings(text, PERMITTED) == []
    assert vendor_names.findings(text) != []
    prose = text.replace("The change is covered.", "Claude Opus 5.5 found nothing.")
    assert [item.found for item in vendor_names.findings(prose, PERMITTED)] == ["Claude", "Opus"]
    other = text.replace("Ready after 2 review passes.", "Ready after 2 review passes, said Claude Fable 5.2.")
    assert [item.found for item in vendor_names.findings(other, PERMITTED)] == ["Claude", "Fable"]
    prompt = text.replace('"prompt":"Review this in full."', '"prompt":"Ask Claude Opus 5.5."')
    assert vendor_names.findings(prompt, PERMITTED) != []
    assert vendor_names.masked("x", frozenset()) == "x"
    assert vendor_names.masked('"model":"Claude Opus 5.5"', PERMITTED) == '"model":"Claude Opus 5.5"'
    inside = (
        f'{REVIEW_BEGIN}\n"model":"Claude Opus 5.5","model_number":"other"\n{REVIEW_END}\n"model":"Claude Opus 5.5"'
    )
    assert vendor_names.masked(inside, PERMITTED).splitlines() == [
        REVIEW_BEGIN,
        '"model":"               ","model_number":"other"',
        REVIEW_END,
        '"model":"Claude Opus 5.5"',
    ]
    assert vendor_names.masked("  Provider: Anthropic  ", PERMITTED) == "  Provider:            "


@pytest.mark.parametrize(
    "line",
    [
        # a record-like line with more text, and names glued to a verified text (Review 1 of ebbbd6f0, D1)
        "Provider: AnthropicOpenAI",
        "First review with Claude Opus 5.5Gemini",
        "Model number: claude-opus-5-5gpt-4o",
        "Provider: Anthropic is who made the reviewer.",
        "Model: Claude Opus 5.5 and Claude Fable 5.2",
        "- Provider: Anthropic",
    ],
)
def test_no_other_name_passes_with_a_verified_one(line: str) -> None:
    text = record(real(OPUS)).replace("</details>", f"</details>\n{line}")
    found = vendor_names.findings(text, PERMITTED)
    assert found != []
    assert {item.line for item in found} == {text.split("\n").index(line) + 1}
    machine = record(real(OPUS)).replace('"model":"Claude Opus 5.5"', '"model":"Claude Opus 5.5Gemini"', 1)
    assert vendor_names.findings(machine, PERMITTED) != []


def test_the_permitted_texts_hold_only_for_their_block() -> None:
    with vendor_names.permitting(PERMITTED):
        assert vendor_names.PERMITTED.get() == PERMITTED
    assert vendor_names.PERMITTED.get() == frozenset()
    with pytest.raises(RuntimeError), vendor_names.permitting(PERMITTED):
        raise RuntimeError("the request failed")
    assert vendor_names.PERMITTED.get() == frozenset()


def test_the_pre_check_hands_the_verified_texts_to_the_executor(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, hub_answer((MAIN, 0, OPUS), (CHILD, 1, OPUS)))

    async def body(env: Env) -> None:
        params = {"repo": GATE_REPO, "number": 1, "body": record(real(OPUS)), "a38_review": True}
        found = await PRECHECKS["github.comment"](precheck_request(env, "github.comment", params))
        assert found.data[a38_models.DATA_KEY] == sorted(PERMITTED)
        plain = await PRECHECKS["github.comment"](
            precheck_request(env, "github.comment", {"repo": GATE_REPO, "number": 1, "body": "Done."})
        )
        assert a38_models.DATA_KEY not in plain.data

    with_gate_github(store_dsn, GateGitHub(), body)


def test_the_client_backstop_reads_the_permitted_texts() -> None:
    path = f"/repos/{REPO}/issues/1/comments"
    body = {"body": record(real(OPUS))}
    assert vendor_names.outgoing("POST", path, body) is not None
    token = vendor_names.PERMITTED.set(PERMITTED)
    try:
        assert vendor_names.outgoing("POST", path, body) is None
    finally:
        vendor_names.PERMITTED.reset(token)
    assert vendor_names.outgoing("POST", path, body) is not None


def executor_context(env: Env, params: dict[str, Any], data: dict[str, Any]) -> OperationContext:
    found = context_for(env, params)
    return OperationContext(
        context=found.context,
        operation=found.operation,
        session=found.session,
        params=found.params,
        data=data,
        attempt=1,
        env=None,
    )


def test_the_executor_posts_the_verified_record_and_nothing_else(store_dsn: str) -> None:
    github = GitHub()
    text = record(real(OPUS))

    async def body(env: Env) -> None:
        data = {a38_models.DATA_KEY: sorted(PERMITTED)}
        result = await EXECUTORS["github.comment"](executor_context(env, comment(text), data))
        assert result["a38"]["run"] == "first"
        assert github.posted == [text]
        with pytest.raises(OperationFailed) as unverified:
            await EXECUTORS["github.comment"](executor_context(env, comment(text), {}))
        assert unverified.value.code == "params_invalid"
        assert "vendor_names=ai_name" in str(unverified.value.message)
        # the permitted texts are for the review record only, and only for that one request
        for named in ("Claude Opus 5.5 says hello.", "Provider: Anthropic"):
            with pytest.raises(OperationFailed) as other:
                await EXECUTORS["github.comment"](executor_context(env, comment(named), data))
            assert "vendor_names=ai_name" in str(other.value.message)
        assert vendor_names.PERMITTED.get() == frozenset()
        assert github.posted == [text]

    with_github(store_dsn, github, body)


# the bypass: a marker inside code (KONZEPT E-80)

FENCED_REPORT = f"Done.\n<details>\n\n~~~~\n{BEGIN_MARK}\n```json\n{{}}\n```\n{END_MARK}\n~~~~\n</details>"
FENCED_REVIEW = f"Done.\n\n```\n{REVIEW_BEGIN}\n{{}}\n{REVIEW_END}\n```"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (FENCED_REPORT, text_rules.REPORT),
        (FENCED_REVIEW, text_rules.REVIEW),
        ("The `A38-REVIEW:v1` marker is quoted.", text_rules.REVIEW),
        ("The `DFX-LOCAL-CI:v1` block is quoted.", text_rules.REPORT),
        ("Read the dfx-local-ci docs.", text_rules.REPORT),
        ("Done.", text_rules.TEXT),
    ],
)
def test_a_marker_inside_code_counts_as_the_guard_reads_it(text: str, kind: str) -> None:
    assert text_rules.kind(text, a38_review=False) == kind


def test_a_text_that_only_names_the_report_is_told_what_to_write() -> None:
    for text in ("Read the dfx-local-ci docs.", "The `DFX-LOCAL-CI` block is generated."):
        broken = text_rules.shape(text, a38_review=False)
        assert [item.code for item in broken] == ["local_ci_report_invalid"]
        assert broken[0].text == text_rules.NAMED_REPORT
    assert text_rules.shape("Read the local CI report docs.", a38_review=False) == []


def test_a_fenced_report_or_review_does_not_pass_as_text() -> None:
    assert [item.code for item in text_rules.shape(FENCED_REPORT, a38_review=False)] == ["local_ci_report_invalid"]
    assert text_rules.shape(FENCED_REVIEW, a38_review=False) == []  # a review: the guard's parser judges it
    mixed = f"```\n{BEGIN_MARK}\n{END_MARK}\n```\n{REVIEW_BEGIN}\n{REVIEW_END}"
    assert [item.code for item in text_rules.shape(mixed, a38_review=False)] == ["review_mixed"]


def test_a_fenced_review_is_judged_by_the_guard_before_it_is_posted(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        with pytest.raises(OperationFailed) as failed:
            await EXECUTORS["github.comment"](context_for(env, comment(FENCED_REVIEW)))
        assert failed.value.code == "params_invalid"
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_a_fenced_report_reaches_the_report_gate(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        with pytest.raises(OperationFailed) as failed:
            await EXECUTORS["github.comment"](context_for(env, comment(FENCED_REPORT)))
        assert str(failed.value.message).startswith("The A38 guard would not accept this local CI report")
        assert github.posted == []

    with_github(store_dsn, github, body)
