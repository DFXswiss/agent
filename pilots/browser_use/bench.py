"""The comparison of the Browser Use pilot: scenarios, prompts, ground truth, scoring and the report.

Two arms run the same three public, read-only scenarios with the same model through the platform browser:

- `baseline`: the `browser_*` tools alone (snapshots, ad-hoc `browser_evaluate` allowed),
- `helpers`: the same tools plus the page helpers of `SKILL.md` / `dist/HELPERS.md`.

One run is one subagent session started with the printed prompt (`subagent.request`, same `model_id` for every run).
Its runtime and model usage come from the platform (`get_usage` by session); the session's final JSON gives the answer
and its trace of browser calls (each tool answer carries `browser_id` and `seq`, the keys of the `browser.action`
record). This module never drives a browser and never calls a model:

    python3 pilots/browser_use/bench.py truth                    # ground truth from the public sources (JSON)
    python3 pilots/browser_use/bench.py prompt <scenario> <arm>  # the prompt of one run
    python3 pilots/browser_use/bench.py prompts                  # write all prompts to bench/prompts/
    python3 pilots/browser_use/bench.py report <runs.json>       # score the runs and print the Markdown report
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

HERE = Path(__file__).resolve().parent
ARMS = ("baseline", "helpers")
USER_AGENT = "Mozilla/5.0 (compatible; dfx-bu-pilot)"
TIMEOUT = 20.0
MAX_PAGES = 50

Fetch = Callable[[str], str]


def fetch(url: str) -> str:
    """The body of a public URL (GET, no credentials)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        return str(answer.read().decode("utf-8"))


@dataclass(frozen=True)
class Scenario:
    id: str
    kind: str
    url: str
    question: str
    answer_shape: str


SCENARIOS = {
    s.id: s
    for s in (
        Scenario(
            id="multipage",
            kind="multi-page public website",
            url="https://quotes.toscrape.com/",
            question=(
                "Follow the pagination of this site from the first page to the last page. How many quotes are on all "
                "pages together, how many of them are by Albert Einstein, and on which page numbers does he appear?"
            ),
            answer_shape='{"total_quotes": <int>, "einstein_quotes": <int>, "einstein_pages": [<int>, ...]}',
        ),
        Scenario(
            id="table",
            kind="dynamic table",
            url="https://datatables.net/examples/core/data_sources/ajax.html",
            question=(
                "The employee table on this page is loaded by Ajax and paged. How many employees work in the office "
                "London, and which of them has the highest salary (name and salary as shown)?"
            ),
            answer_shape='{"london_count": <int>, "top_name": "<name>", "top_salary": "<salary as shown>"}',
        ),
        Scenario(
            id="download",
            kind="public download",
            url="https://www.iana.org/assignments/media-types/media-types.xhtml",
            question=(
                "Find the CSV file of the 'font' media types registry on this page, download it with the browser "
                "(browser_download), read the downloaded file and answer: how many font media types does it list, "
                "and what are their names (column Name)?"
            ),
            answer_shape='{"font_count": <int>, "font_names": ["<name>", ...]}',
        ),
    )
}


# -- ground truth ------------------------------------------------------------------------------------------------


def truth_multipage(get: Fetch) -> dict[str, Any]:
    url: str | None = SCENARIOS["multipage"].url
    total = 0
    pages: list[int] = []
    count = 0
    number = 0
    while url is not None and number < MAX_PAGES:
        number += 1
        html = get(url)
        authors = re.findall(r'<small class="author"[^>]*>([^<]+)</small>', html)
        total += len(authors)
        here = sum(1 for author in authors if author.strip() == "Albert Einstein")
        count += here
        if here:
            pages.append(number)
        found = re.search(r'<li class="next">\s*<a href="([^"]+)"', html)
        url = urljoin(url, found.group(1)) if found else None
    return {"total_quotes": total, "einstein_quotes": count, "einstein_pages": pages}


def _salary(value: str) -> int:
    return int(re.sub(r"[^0-9]", "", value) or 0)


def truth_table(get: Fetch) -> dict[str, Any]:
    data = json.loads(get(urljoin(SCENARIOS["table"].url, "../ajax/data/arrays.txt")))["data"]
    london = [row for row in data if row[2] == "London"]
    top = max(london, key=lambda row: _salary(row[5]))
    return {"london_count": len(london), "top_name": top[0], "top_salary": top[5]}


def truth_download(get: Fetch) -> dict[str, Any]:
    rows = list(csv.DictReader(io.StringIO(get(urljoin(SCENARIOS["download"].url, "font.csv")))))
    return {"font_count": len(rows), "font_names": [row["Name"] for row in rows]}


TRUTH: dict[str, Callable[[Fetch], dict[str, Any]]] = {
    "multipage": truth_multipage,
    "table": truth_table,
    "download": truth_download,
}


def truth(get: Fetch = fetch) -> dict[str, dict[str, Any]]:
    return {name: build(get) for name, build in TRUTH.items()}


# -- prompts -----------------------------------------------------------------------------------------------------

COMMON = """\
You take part in a measured comparison of browser work. Work alone and efficiently.

Task ({kind}): open {url} in the platform browser and answer this question:
{question}

Start: request_operation type browser.open with params {{"url": "{url}", "idle_seconds": 900}}. While its status is
pending, wait with get_operation (wait_seconds 30) until it succeeds (up to 25 minutes; the platform may queue the
browser VM). Note its ready_ms. Then work on the open browser.

Rules:
- Use only the platform browser tools (mcp__platform__browser_*) for the web. Do not use WebSearch, the work VM
  (workvm_*), curl, subagents or any other way to reach a website, and do not guess.
- Read only: no sign-in, no form that changes anything. Open every page you use with browser_navigate (or by a
  click/select in the browser), so that it is part of the browser's action record.
- Note the seq of every browser tool answer for your trace.
- When you are done, close the browser with request_operation type browser.close.
{arm}
Finish with exactly one fenced json block and nothing after it:
```json
{{"answer": {shape},
 "ready_ms": <int, from browser.open>,
 "pages_used": ["<every URL whose content your answer depends on>"],
 "trace": [{{"seq": <int>, "tool": "<browser tool>", "url": "<url after the call>", "helper": "<helper or null>"}}]}}
```
"""

BASELINE_ARM = "- Work with the browser tools as you normally would.\n"

HELPERS_ARM = """\
- Use the page helpers below for reading (follow the skill). Copy a helper's expression unchanged, replace only
  __ARGS__ with your JSON arguments, and write its name into "helper" of the trace entry.

<skill>
{skill}
</skill>

<helpers>
{helpers}
</helpers>
"""


def prompt(scenario: str, arm: str, root: Path = HERE) -> str:
    if scenario not in SCENARIOS:
        raise KeyError(f"unknown scenario {scenario!r}")
    if arm not in ARMS:
        raise KeyError(f"unknown arm {arm!r}")
    s = SCENARIOS[scenario]
    if arm == "baseline":
        part = BASELINE_ARM
    else:
        catalog = json.loads((root / "dist" / "helpers.json").read_text("utf-8"))["helpers"]
        helpers = "\n".join(f"{name}: {item['template']}" for name, item in catalog.items())
        part = HELPERS_ARM.format(skill=(root / "SKILL.md").read_text("utf-8").strip(), helpers=helpers)
    return COMMON.format(kind=s.kind, url=s.url, question=s.question, arm=part, shape=s.answer_shape)


def write_prompts(root: Path = HERE) -> list[Path]:
    """Write every prompt to `bench/prompts/<scenario>-<arm>.md` (the files the runs were started with)."""
    out = root / "bench" / "prompts"
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for scenario in SCENARIOS:
        for arm in ARMS:
            path = out / f"{scenario}-{arm}.md"
            path.write_text(prompt(scenario, arm, root), encoding="utf-8")
            paths.append(path)
    return paths


# -- scoring -----------------------------------------------------------------------------------------------------


def final_json(text: str) -> dict[str, Any] | None:
    """The last fenced json block of a session's final text, None when there is none or it does not parse."""
    blocks = re.findall(r"```json\s*(.*?)```", text, flags=re.S)
    if not blocks:
        return None
    try:
        value = json.loads(blocks[-1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _norm(value: Any) -> Any:
    """Strings case- and space-insensitive; lists as sets of the canonical JSON of their normalised items."""
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip().casefold()
    if isinstance(value, list):
        return frozenset(_key(item) for item in value)
    return value


def _key(value: Any) -> str:
    if isinstance(value, list):
        return json.dumps(sorted(_key(item) for item in value))
    return json.dumps(_norm(value), sort_keys=True)


def correct(expected: dict[str, Any], answer: Any) -> tuple[int, int]:
    """`(right, total)` fields of the answer (strings case- and space-insensitive, lists as sets)."""
    if not isinstance(answer, dict):
        return 0, len(expected)
    right = sum(1 for key, value in expected.items() if key in answer and _norm(answer[key]) == _norm(value))
    return right, len(expected)


def _url_key(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/') or '/'}"


def coverage(result: dict[str, Any]) -> dict[str, Any]:
    """What of the run the browser.action record covers, from the run's trace.

    `pages`: pages used that the trace shows as the URL after a browser call (navigate, click, download ...);
    `calls`: trace entries; `seq_gaps`: seq numbers between 1 and the largest seq that the trace does not name
    (a call the session did not report); `helper_calls`: browser_evaluate calls that name a helper, whose expression
    the record identifies by its header.
    """
    trace = [entry for entry in result.get("trace") or [] if isinstance(entry, dict)]
    used = [url for url in result.get("pages_used") or [] if isinstance(url, str)]
    seen = {_url_key(str(entry.get("url") or "")) for entry in trace}
    covered = [url for url in used if _url_key(url) in seen]
    seqs = sorted({entry["seq"] for entry in trace if isinstance(entry.get("seq"), int)})
    gaps = sorted(set(range(1, seqs[-1] + 1)) - set(seqs)) if seqs else []
    helpers = [e for e in trace if e.get("tool") in ("browser_evaluate", "mcp__platform__browser_evaluate")]
    return {
        "pages_used": len(used),
        "pages_recorded": len(covered),
        "pages_missing": [url for url in used if url not in covered],
        "calls": len(trace),
        "seq_gaps": gaps,
        "evaluate_calls": len(helpers),
        "helper_calls": sum(1 for e in helpers if e.get("helper")),
    }


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def runtime(run: dict[str, Any]) -> float | None:
    """Seconds from the session's start (`usage.created_at`) to the end of its turn (`finished_at`)."""
    start = _instant((run.get("usage") or {}).get("created_at"))
    end = _instant(run.get("finished_at"))
    return round((end - start).total_seconds(), 1) if start and end else None


def score(runs: dict[str, Any], expected: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per run: the scenario, the arm, success, runtime, usage (a `get_usage` row) and coverage."""
    rows = []
    for run in runs["runs"]:
        parsed = final_json(run.get("final_text", "")) or {}
        right, total = correct(expected[run["scenario"]], parsed.get("answer"))
        usage = run.get("usage") or {}
        cost = usage.get("cost_micro_usd")
        total_s = runtime(run)
        ready = parsed.get("ready_ms")
        start_s = ready / 1000 if isinstance(ready, int) and not isinstance(ready, bool) else None
        rows.append(
            {
                "scenario": run["scenario"],
                "arm": run["arm"],
                "session": run.get("session_id"),
                "success": right == total,
                "fields": f"{right}/{total}",
                "runtime_s": total_s,
                "vm_start_s": start_s,
                "net_s": round(total_s - start_s, 1) if total_s is not None and start_s is not None else None,
                "requests": usage.get("requests"),
                "input_tokens": usage.get("input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "cache_read_tokens": usage.get("cache_read_tokens"),
                "cache_write_tokens": usage.get("cache_write_tokens"),
                "cost_usd": None if cost is None else cost / 1_000_000,
                "coverage": coverage(parsed),
            }
        )
    return rows


def _cell(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def report(rows: list[dict[str, Any]], model: str) -> str:
    head = (
        "| Scenario | Arm | Success | Fields | Runtime s | VM start s | Net s | Requests | Input tok | Output tok | "
        "Cache read tok | Cache write tok | Cost USD | Browser calls | Evaluate (helper) | Pages recorded | Seq gaps |"
    )
    lines = [f"Model of every run: `{model}`.", "", head, "|" + "---|" * 17]
    for r in rows:
        c = r["coverage"]
        cells = [
            r["scenario"],
            r["arm"],
            r["success"],
            r["fields"],
            r["runtime_s"],
            r["vm_start_s"],
            r["net_s"],
            r["requests"],
            r["input_tokens"],
            r["output_tokens"],
            r["cache_read_tokens"],
            r["cache_write_tokens"],
            r["cost_usd"],
            c["calls"],
            f"{c['evaluate_calls']} ({c['helper_calls']})",
            f"{c['pages_recorded']}/{c['pages_used']}",
            len(c["seq_gaps"]),
        ]
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str], get: Fetch = fetch) -> int:
    if argv == ["truth"]:
        print(json.dumps(truth(get), indent=2))
        return 0
    if len(argv) == 3 and argv[0] == "prompt":
        try:
            print(prompt(argv[1], argv[2]))
        except KeyError as error:
            print(error.args[0], file=sys.stderr)
            return 2
        return 0
    if argv == ["prompts"]:
        for path in write_prompts():
            print(path.relative_to(HERE))
        return 0
    if len(argv) == 2 and argv[0] == "report":
        runs = json.loads(Path(argv[1]).read_text("utf-8"))
        print(report(score(runs, runs["truth"]), runs["model"]), end="")
        return 0
    print("usage: bench.py truth | prompt <scenario> <arm> | prompts | report <runs.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
