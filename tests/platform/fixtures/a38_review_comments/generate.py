"""Writes the shared fixture set of A38 review comments (ADR-1137 section 5) next to this file.

`python tests/platform/fixtures/a38_review_comments/generate.py` writes one `<name>.txt` per comment body: plain
text, not Markdown, because the bodies are byte-exact comments that the Markdown rules of ADR-1040 do not apply to.
They are review records of both runs (schemas v1 and v2) with and without defects, `n_a` runs, wrong and stale heads,
malformed blocks, broken visible texts and human records, and comments that only look like a review. The parity test
`tests/platform/hub/pulls/test_a38_review_parity.py` runs every file through the hub's parser and the A38 guard's and
requires equal answers; a new case is a new entry of `cases()` and a new run of this script. No secret and no person's
data: the heads are invented, the reviewer is a review session's ID.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
OTHER = "0123456789abcdef0123456789abcdef01234567"
HEAD64 = "ab" * 32
MODEL = "Review session 01a27476-3fa3-7a69-99dc-a9f86364b961"
NUMBER = "01a27476-3fa3-7a69-99dc-a9f86364b961"
COMPLIANCE = (
    "Read CONTRIBUTING.md and REVIEW.md at the base revision. "
    "Review this pull request against those files and against the linked issue. "
    "Do not change any files."
)
PROMPT = COMPLIANCE + " Review the complete diff for logical correctness."
FIRST = ("conformity-a", "logic-a")
SECOND = ("conformity-b", "logic-b")


def lane(lane_id: Any, *, prompt: Any = PROMPT, model: Any = MODEL, **change: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": lane_id,
        "result": "pass",
        "status": "complete",
        "provider": "agent",
        "model": model,
        "model_number": NUMBER,
        "prompt": prompt,
    }
    found.update(change)
    return {key: value for key, value in found.items() if value is not None}


def payload(run: tuple[str, str] = FIRST, **change: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane(run[0]), lane(run[1])],
    }
    if run == SECOND:
        found["blocks_merge"] = False
    found.update(change)
    return {key: value for key, value in found.items() if value is not None}


def record_lines(data: dict[str, Any], *, model: str = MODEL) -> list[str]:
    lanes = [item for item in data.get("lanes", []) if isinstance(item, dict)]
    ids = [item.get("id") for item in lanes]
    pair = SECOND if SECOND[0] in ids else FIRST
    lines = [f"Head: `{data.get('head')}`", f"Runs: `{pair[0]}` with `{pair[1]}`. Two reviews are required.", ""]
    for item in lanes:
        lines.append(f"Lane `{item.get('id')}`:")
        if item.get("result") == "n_a":
            lines.append("Result: n_a")
        else:
            lines += [
                f"Provider: {item.get('provider', 'agent')}",
                f"Model: {item.get('model', model)}",
                f"Model number: {item.get('model_number', NUMBER)}",
                "Result: pass",
                "Prompt:",
                "```text",
                str(item.get("prompt", PROMPT)),
                "```",
            ]
        lines.append("")
    lines.append(f"Final result: `passes` {data.get('passes')}, `defects` {data.get('defects')}.")
    lines.append(f"Set aside: {data.get('set_aside', 'none')}")
    return lines


def visible(data: dict[str, Any], *, model: str = MODEL) -> list[str]:
    ids = [item.get("id") for item in data.get("lanes", []) if isinstance(item, dict)]
    passes = data.get("passes")
    if SECOND[0] in ids:
        defects = data.get("defects")
        if data.get("blocks_merge") is True:
            en, de = "There are defects that must be fixed.", "Es gibt Mängel, die behoben werden müssen."
        elif isinstance(defects, int) and defects > 0:
            en, de = (
                "There are defects that do not block the merge.",
                "Es gibt Mängel, die den Merge nicht blockieren.",
            )
        else:
            en, de = "No defects.", "Keine Mängel."
        return ["EN:", f"Second review with {model}", en, "", "DE:", f"Zweiter Review mit {model}", de, ""]
    return [
        "EN:",
        f"First review with {model}",
        f"Ready after {passes} review passes.",
        "The change does what it says.",
        "",
        "DE:",
        f"Erster Review mit {model}",
        f"Bereit nach {passes} Review-Durchläufen.",
        "Die Änderung tut, was sie sagt.",
        "",
    ]


def comment(
    data: Any,
    *,
    top: list[str] | None = None,
    record: list[str] | None = None,
    block: str | None = None,
    tail: str = "",
) -> str:
    lines = visible(data) if top is None else top
    lines = [*lines, "<details>", "<summary>Details</summary>", ""]
    lines += record_lines(data) if record is None else record
    fence = json.dumps(data, separators=(",", ":")) if block is None else block
    lines += ["", "<!-- A38-REVIEW:v1 -->", "```json", fence, "```", "<!-- /A38-REVIEW:v1 -->", "", "</details>", tail]
    return "\n".join(lines)


def raw(top: list[str], data: dict[str, Any]) -> str:
    """Visible lines and the block, nothing else (no record, no details)."""
    fence = json.dumps(data, separators=(",", ":"))
    return "\n".join([*top, "<!-- A38-REVIEW:v1 -->", "```json", fence, "```", "<!-- /A38-REVIEW:v1 -->"])


def replaced(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new)


def cases() -> Iterator[tuple[str, str]]:  # noqa: PLR0915 - one list of cases
    first, second = payload(), payload(SECOND)
    yield "first-no-defect", comment(first)
    yield "first-head64", comment(payload(head=HEAD64))
    yield "second-no-defect", comment(second)
    blocking = payload(SECOND, defects=2, blocks_merge=True)
    yield "second-blocking", comment(blocking)
    nonblocking = payload(SECOND, defects=1, blocks_merge=False)
    yield "second-non-blocking", comment(nonblocking)
    v1 = payload(
        schema="a38-review/v1",
        set_aside=None,
        lanes=[lane(i, provider=None, model=None, model_number=None, prompt=None) for i in FIRST],
    )
    yield "first-v1", comment(v1)
    v1_second = payload(
        SECOND,
        schema="a38-review/v1",
        set_aside=None,
        blocks_merge=None,
        lanes=[lane(i, provider=None, model=None, model_number=None, prompt=None) for i in SECOND],
    )
    yield "second-v1", comment(v1_second)
    yield (
        "second-v1-defects",
        comment(payload(SECOND, schema="a38-review/v1", set_aside=None, blocks_merge=None, defects=1)),
    )
    yield "wrong-head", comment(payload(head=OTHER))
    yield "stale-head", comment(first, record=record_lines(payload(head=OTHER)))
    # comments that only look like a review
    yield "mention-only", "We will post the A38-REVIEW:v1 block later."
    yield "plain-comment", "LGTM, thanks."
    yield "empty-markers", "<!-- A38-REVIEW:v1 --><!-- /A38-REVIEW:v1 -->"
    yield "markers-reversed", "<!-- /A38-REVIEW:v1 -->\n```json\n{}\n```\n<!-- A38-REVIEW:v1 -->"
    yield "markers-twice", comment(first) + "\n<!-- A38-REVIEW:v1 -->"
    yield "two-fences", comment(first, block=json.dumps(first) + "\n```\n```json\n{}")
    yield "no-fence", replaced(comment(first), "```json", "```text")
    yield "json-invalid", comment(first, block="{not json")
    yield "json-duplicate-key", comment(first, block='{"head":"a","head":"b"}')
    yield "json-nan", comment(first, block='{"passes":NaN}')
    yield "json-array", comment(first, block="[1,2]")
    yield "mixed-report", comment(first, tail="<!-- DFX-LOCAL-CI:v1 -->")
    yield "mixed-report-end", comment(first, tail="<!-- /DFX-LOCAL-CI:v1 -->")
    # the declaration
    yield "unknown-key", comment(payload(extra=1))
    yield "schema-v3", comment(payload(schema="a38-review/v3"))
    yield "set-aside-placeholder", comment(payload(set_aside="todo"))
    yield "set-aside-blank", comment(payload(set_aside=" "))
    yield "set-aside-missing", comment(payload(set_aside=None))
    yield "head-short", comment(payload(head="abc"))
    yield "head-number", comment(payload(head=5))
    yield "passes-zero", comment(payload(passes=0))
    yield "passes-text", comment(payload(passes="1"))
    yield "passes-bool", comment(payload(passes=True))
    yield "first-defects", comment(payload(defects=1))
    yield "first-defects-text", comment(payload(defects="0"))
    yield "first-blocks-merge", comment(payload(blocks_merge=False))
    yield "blocks-merge-text", comment(payload(SECOND, blocks_merge="true"))
    yield "second-flag-missing", comment(payload(SECOND, blocks_merge=None))
    yield "second-blocking-zero", comment(payload(SECOND, blocks_merge=True, defects=0))
    yield "second-negative", comment(payload(SECOND, blocks_merge=False, defects=-1))
    yield "second-defects-text", comment(payload(SECOND, blocks_merge=False, defects="1"))
    yield "lanes-missing", comment(payload(lanes=None))
    yield "lanes-not-list", comment(payload(lanes="x"))
    yield "lanes-empty", comment(payload(lanes=[]))
    yield "lane-not-object", comment(payload(lanes=["x", lane("logic-a")]))
    yield "lane-id-unknown", comment(payload(lanes=[lane("conformity-z"), lane("logic-a")]))
    yield "lane-id-number", comment(payload(lanes=[lane(7), lane("logic-a")]))
    yield "lane-twice", comment(payload(lanes=[lane("logic-a"), lane("logic-a")]))
    yield "half-run", comment(payload(lanes=[lane("conformity-a")]))
    yield "two-runs", comment(payload(lanes=[lane(i) for i in (*FIRST, *SECOND)]))
    yield "lane-result-fail", comment(payload(lanes=[lane("conformity-a", result="fail"), lane("logic-a")]))
    yield "lane-status-running", comment(payload(lanes=[lane("conformity-a", status="running"), lane("logic-a")]))
    yield "lane-extra-key", comment(payload(lanes=[lane("conformity-a", extra=1), lane("logic-a")]))
    yield "lane-provider-missing", comment(payload(lanes=[lane("conformity-a", provider=None), lane("logic-a")]))
    yield "lane-provider-number", comment(payload(lanes=[lane("conformity-a", provider=3), lane("logic-a")]))
    yield (
        "lane-model-number-placeholder",
        comment(payload(lanes=[lane("conformity-a", model_number="tbd"), lane("logic-a")])),
    )
    yield (
        "lane-provider-placeholder",
        comment(payload(lanes=[lane("conformity-a", provider="unknown"), lane("logic-a")])),
    )
    yield "lane-model-placeholder", comment(payload(lanes=[lane("conformity-a", model="n/a"), lane("logic-a")]))
    yield "lane-model-long", comment(payload(lanes=[lane("conformity-a", model="m" * 201), lane("logic-a")]))
    yield "lane-model-differs", comment(payload(lanes=[lane("conformity-a", model="Another session"), lane("logic-a")]))
    yield "lane-prompt-short", comment(payload(lanes=[lane("conformity-a", prompt="Review it"), lane("logic-a")]))
    yield "lane-prompt-placeholder", comment(payload(lanes=[lane("conformity-a", prompt="todo"), lane("logic-a")]))
    yield "lane-prompt-blank", comment(payload(lanes=[lane("conformity-a", prompt="   "), lane("logic-a")]))
    yield "lane-prompt-number", comment(payload(lanes=[lane("conformity-a", prompt=5), lane("logic-a")]))
    yield (
        "lane-prompt-marker",
        comment(payload(lanes=[lane("conformity-a", prompt=PROMPT + " <!-- A38-REVIEW:v1 -->"), lane("logic-a")])),
    )
    yield (
        "lane-prompt-no-rules",
        comment(
            payload(lanes=[lane("conformity-a", prompt="Review the complete diff carefully please."), lane("logic-a")])
        ),
    )
    na = {"id": "conformity-a", "result": "n_a", "evidence": f"markdown-only rebase, previously approved at {OTHER}"}
    na2 = dict(na, id="logic-a")
    yield "na-run", comment(payload(lanes=[na, na2], set_aside="none"))
    yield (
        "na-run-head",
        comment(payload(lanes=[dict(na, evidence=f"markdown-only rebase, previously approved at {HEAD}"), na2])),
    )
    yield (
        "na-differ",
        comment(payload(lanes=[na, dict(na2, evidence=f"markdown-only rebase, previously approved at {HEAD64}")])),
    )
    yield "na-malformed", comment(payload(lanes=[dict(na, extra=1), na2]))
    yield "na-evidence", comment(payload(lanes=[dict(na, evidence="markdown only"), na2]))
    yield "na-evidence-number", comment(payload(lanes=[dict(na, evidence=7), na2]))
    yield "na-mixed", comment(payload(lanes=[na, lane("logic-a")]))
    # the visible text
    top = visible(first)
    yield "visible-no-en", comment(first, top=top[1:])
    yield "visible-title-other", comment(first, top=["EN:", "First review with Other", *top[2:]])
    yield "visible-title-de-other", comment(first, top=[*top[:6], "Erster Review mit Other", *top[7:]])
    yield (
        "visible-title-placeholder",
        comment(first, top=["EN:", "First review with tbd", *top[2:6], "Erster Review mit tbd", *top[7:]]),
    )
    yield (
        "visible-no-title",
        comment(
            first, top=["EN:", "Ready after 1 review passes.", "x", "", "DE:", "Bereit nach 1 Review-Durchläufen.", "y"]
        ),
    )
    yield "visible-ready-wrong", comment(first, top=[*top[:2], "Ready after 2 review passes.", *top[3:]])
    yield "visible-no-summary", comment(first, top=[*top[:3], "DE:", *top[6:]])
    yield "visible-no-de", comment(first, top=top[:4])
    yield "visible-de-other", comment(first, top=[*top[:5], "FR:", *top[6:]])
    yield "visible-de-ready-wrong", comment(first, top=[*top[:7], "Bereit nach 3 Review-Durchläufen.", *top[8:]])
    yield "visible-de-no-summary", comment(first, top=top[:8])
    yield "visible-text-before", comment(first, top=["Hello", *top])
    yield "visible-blank-lines", comment(first, top=["", "EN:", "", *top[1:3], "", *top[3:]])
    stop = visible(second)
    yield "second-visible-sentence", comment(second, top=[*stop[:2], "There are defects.", *stop[3:]])
    yield "second-visible-banned", comment(second, top=[*stop, "Ready after 1 review passes."])
    yield "second-visible-title", comment(second, top=["EN:", "Second review with Other", *stop[2:]])
    yield "second-visible-short", comment(second, top=stop[:3])
    yield "second-flag-sentence", comment(payload(SECOND, blocks_merge="no"), top=stop)
    yield "second-v1-flag", comment(payload(SECOND, schema="a38-review/v1", set_aside=None), top=stop)
    yield "second-defects-none", comment(payload(SECOND, defects=None), top=stop)
    yield (
        "model-line-twice",
        comment(first, record=[*record_lines(first)[:5], "Model: Other", *record_lines(first)[5:]]),
    )
    rec = record_lines(first)
    no_model = [line for line in rec if not line.startswith("Model:")]
    yield "record-model-missing", comment(first, record=no_model)
    yield (
        "record-model-empty",
        comment(first, record=[line if not line.startswith("Model:") else "Model: **" for line in rec]),
    )
    yield (
        "record-model-differs",
        comment(
            first,
            record=[
                line.replace(f"Model: {MODEL}", "Model: Other session", 1) if line == f"Model: {MODEL}" else line
                for line in rec
            ],
        ),
    )
    # the human record
    yield "record-missing", comment(first, record=[])
    yield "record-only-lane", comment(first, record=["Lane `conformity-a`:"])
    yield "record-head-other", comment(first, record=[line.replace(HEAD, OTHER) for line in rec])
    yield "record-head-negated", comment(first, record=[f"Head: not `{HEAD}`", *rec[1:]])
    yield "record-head-two", comment(first, record=[f"Head: `{HEAD}` or `{OTHER}`", *rec[1:]])
    yield "record-head-missing", comment(first, record=rec[1:])
    yield "record-runs-missing", comment(first, record=[rec[0], *rec[2:]])
    yield "record-runs-other", comment(first, record=[rec[0], "Runs: `conformity-b` with `logic-b`.", *rec[2:]])
    yield "record-runs-reversed", comment(first, record=[rec[0], "Runs: `logic-a` with `conformity-a`.", *rec[2:]])
    yield "record-runs-negated", comment(first, record=[rec[0], "Runs: not `conformity-a` with `logic-a`.", *rec[2:]])
    yield "record-runs-mixed", comment(first, record=[rec[0], "Runs: `conformity-a` with `logic-b`.", *rec[2:]])
    yield (
        "record-runs-three",
        comment(first, record=[rec[0], "Runs: `conformity-a`, `logic-a` and `logic-a` with `conformity-a`.", *rec[2:]]),
    )
    yield (
        "record-runs-one-id",
        comment(first, record=[rec[0], "Runs: `conformity-a` alone; `logic-a` with `conformity-a`.", *rec[2:]]),
    )
    yield (
        "record-runs-both",
        comment(
            first, record=[rec[0], "Runs: `conformity-a` with `logic-a`; not `conformity-a` with `logic-a`.", *rec[2:]]
        ),
    )
    yield "record-runs-und", comment(first, record=[rec[0], "Runs: `conformity-a` mit `logic-a` und weiter.", *rec[2:]])
    yield "record-lane-header-missing", comment(first, record=[line for line in rec if line != "Lane `logic-a`:"])
    yield "record-final-missing", comment(first, record=[line for line in rec if not line.startswith("Final")])
    for name, final in (
        ("record-final-wrong", "Final result: `passes` 2, `defects` 0."),
        ("record-final-number-first", "Final result: 1 passes, 0 defects."),
        ("record-final-defect", "Final result: passes 1, defect 0."),
        ("record-final-negated-pass", "Final result: passes 1, defects 0. Not passes 1."),
        ("record-final-negated-defect", "Final result: passes 1, defects 0; no defects 0."),
        ("record-final-no-defects", "Final result: passes 1."),
        ("record-final-no-passes", "Final result: defects 0."),
        ("record-final-only-negated", "Final result: not 1 passes, defects 0."),
        ("record-final-wrong-defects", "Final result: passes 1, defects 3."),
        ("record-final-glued", "Final result: 1 passes 0 defects."),
    ):
        yield name, comment(first, record=[line if not line.startswith("Final") else final for line in rec])
    yield "record-final-text-passes", comment(payload(passes="x"), record=rec)
    yield "record-set-aside-missing", comment(first, record=[line for line in rec if not line.startswith("Set aside")])
    yield "record-set-aside-placeholder", comment(first, record=[*rec[:-1], "Set aside: tbd"])
    yield (
        "record-set-aside-bullets",
        comment(
            payload(set_aside="first item\nsecond item"),
            record=[*rec[:-1], "Set aside:", "- first item", "- second item"],
        ),
    )
    yield "record-set-aside-bullets-bad", comment(first, record=[*rec[:-1], "Set aside:", "- tbd"])
    yield "record-set-aside-bullets-none", comment(first, record=[*rec[:-1], "Set aside:", "nothing"])
    yield "record-set-aside-two", comment(first, record=[*rec[:-1], "Set aside:", "- one", "Set aside: none"])
    yield "record-set-aside-differs", comment(payload(set_aside="the export"), record=rec)
    yield (
        "record-set-aside-text",
        comment(payload(set_aside="the export"), record=[*rec[:-1], "Set aside: the export."]),
    )
    yield "record-fence-open", comment(first, record=[*rec, "```text", "open"])
    yield "record-fence-marker", comment(first, record=[*rec, "```text", "<!-- /A38-REVIEW:v1 -->", "```"])
    prompt_at = rec.index("Prompt:")
    yield "record-prompt-missing", comment(first, record=[line for index, line in enumerate(rec) if index != prompt_at])
    yield (
        "record-prompt-other",
        comment(first, record=[line.replace(PROMPT, "Review the complete diff carefully please.") for line in rec]),
    )
    yield (
        "record-prompt-differs",
        comment(first, record=[line.replace(PROMPT, PROMPT + " Also tests.", 1) for line in rec]),
    )
    yield "record-prompt-placeholder", comment(first, record=[line.replace(PROMPT, "todo") for line in rec])
    yield "record-result-fail", comment(first, record=[line.replace("Result: pass", "Result: fail") for line in rec])
    for name, result in (
        ("record-result-negated", "Result: not passed"),
        ("record-result-passed-and-failed", "Result: passed, then fail"),
        ("record-result-pass-na", "Result: pass with n_a"),
        ("record-result-no-pass", "Result: done"),
        ("record-result-didnt", "Result: didn't pass"),
        ("record-result-cannot", "Result: cannot pass"),
        ("record-result-wont", "Result: won't pass"),
        ("record-result-isnt", "Result: isn't passed"),
        ("record-result-havent", "Result: haven't passed"),
        ("record-result-negated-fail", "Result: passed, no fail"),
    ):
        yield name, comment(first, record=[line if line != "Result: pass" else result for line in rec])
    yield "record-provider-missing", comment(first, record=[line for line in rec if not line.startswith("Provider")])
    yield (
        "record-provider-two",
        comment(
            first,
            record=[line if not line.startswith("Provider") else "Provider: agent\nProvider: other" for line in rec],
        ),
    )
    yield (
        "record-model-number-missing",
        comment(first, record=[line for line in rec if not line.startswith("Model number")]),
    )
    yield (
        "record-provider-differs",
        comment(first, record=[line.replace("Provider: agent", "Provider: someone") for line in rec]),
    )
    yield (
        "record-number-differs",
        comment(first, record=[line.replace(f"Model number: {NUMBER}", "Model number: 7") for line in rec]),
    )
    yield (
        "record-emphasis",
        comment(first, record=[f"**{line}**" if line.startswith(("Head", "Final")) else line for line in rec]),
    )
    yield "record-extra-lane", comment(first, record=[*rec[:2], "Lane `conformity-z`:", *rec[2:]])
    na_payload = payload(lanes=[na, na2])
    na_rec = record_lines(na_payload)
    yield "na-record-model", comment(na_payload, record=[*na_rec[:4], "Model: x", *na_rec[4:]])
    yield (
        "na-record-fence",
        comment(na_payload, record=[*na_rec[:4], "```text", "prompt text here", "```", *na_rec[4:]]),
    )
    yield (
        "na-record-result",
        comment(na_payload, record=[line.replace("Result: n_a", "Result: pass") for line in na_rec]),
    )
    yield "na-record-no-result", comment(na_payload, record=[line for line in na_rec if not line.startswith("Result")])
    for name, result in (
        ("na-record-negated", "Result: not n_a"),
        ("na-record-plus-pass", "Result: n_a, passed"),
        ("na-record-plus-fail", "Result: n_a and fail"),
        ("na-record-plain", "Result: skipped"),
    ):
        yield name, comment(na_payload, record=[line if line != "Result: n_a" else result for line in na_rec])
    yield "visible-blank-after-de", comment(first, top=[*top[:6], "", *top[6:]])
    yield (
        "prompt-escaped-marker",
        comment(
            first,
            block=json.dumps(
                payload(lanes=[lane("conformity-a", prompt=PROMPT + " <!-- A38-REVIEW:v1 -->"), lane("logic-a")])
            ).replace("<", "\\u003c"),
        ),
    )
    # a comment of nothing but its titles and its block: the visible text ends early
    yield "bare-second-na", raw(["EN:", "Second review"], payload(SECOND, lanes=[dict(na, id=i) for i in SECOND]))
    yield "bare-first-na", raw(["EN:", "First review"], payload(lanes=[na, na2]))
    v1_rec = record_lines(v1)
    yield (
        "v1-record-provider-other",
        comment(v1, record=[line.replace("Provider: agent", "Provider: someone") for line in v1_rec]),
    )
    yield "lanes-order-differs", comment(payload(lanes=[lane("logic-a"), lane("conformity-a")]), record=rec)
    # the optional `classes` of a v2 block (ADR-2294): the count of each class, its merge blockers the `defects`
    todos = {"merge_blocker": 0, "task_todo": 2, "hint": 1}
    yield "classes-first", comment(payload(classes=todos))
    yield "classes-second-todos", comment(payload(SECOND, classes=todos))
    blockers = {"merge_blocker": 2, "task_todo": 1, "hint": 0}
    yield "classes-second-blocking", comment(payload(SECOND, defects=2, blocks_merge=True, classes=blockers))
    yield "classes-first-blocker", comment(payload(defects=1, classes=dict(todos, merge_blocker=1)))
    yield "classes-defects-differ", comment(payload(SECOND, defects=1, blocks_merge=True, classes=blockers))
    one = dict(todos, merge_blocker=1)
    yield "classes-flag-differs", comment(payload(SECOND, defects=1, blocks_merge=False, classes=one))
    yield "classes-key-missing", comment(payload(classes={"merge_blocker": 0, "task_todo": 1}))
    yield "classes-key-extra", comment(payload(classes=dict(todos, other=0)))
    yield "classes-negative", comment(payload(classes=dict(todos, hint=-1)))
    yield "classes-bool", comment(payload(classes=dict(todos, task_todo=True)))
    yield "classes-text", comment(payload(classes=dict(todos, merge_blocker="0")))
    yield "classes-not-object", comment(payload(classes=[0, 2, 1]))
    yield "classes-v1", comment(payload(schema="a38-review/v1", set_aside=None, classes=todos))


def main() -> None:
    for pattern in ("*.txt", "*.md"):
        for old in HERE.glob(pattern):
            old.unlink()
    for name, body in cases():
        (HERE / f"{name}.txt").write_text(body, encoding="utf-8")


if __name__ == "__main__":
    main()
