"""bench.py of the Browser Use pilot: ground truth (sources mocked), prompts, scoring, coverage and the report."""

from __future__ import annotations

import io
import json
import runpy
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.no_pg

QUOTE = '<div class="quote"><small class="author" itemprop="author">{}</small></div>'
SOURCES = {
    "https://quotes.toscrape.com/": QUOTE.format("Albert Einstein")
    + QUOTE.format("Jane Austen")
    + '<ul class="pager"><li class="next">\n <a href="/page/2/">Next</a></li></ul>',
    "https://quotes.toscrape.com/page/2/": QUOTE.format("Jane Austen")
    + '<ul class="pager"><li class="previous"><a href="/page/1/">Previous</a></li></ul>',
    "https://datatables.net/examples/core/ajax/data/arrays.txt": json.dumps(
        {
            "data": [
                ["Ann", "Dev", "London", "1", "2011-01-01", "$900"],
                ["Bob", "Ops", "London", "2", "2011-01-01", "$1,200"],
                ["Cid", "Ops", "Tokyo", "3", "2011-01-01", "$9,999"],
            ]
        }
    ),
    "https://www.iana.org/assignments/media-types/font.csv": "Name,Template,Reference\r\notf,font/otf,[RFC]\r\n"
    "ttf,font/ttf,[RFC]\r\n",
}
TRUTH = {
    "multipage": {"total_quotes": 3, "einstein_quotes": 1, "einstein_pages": [1]},
    "table": {"london_count": 2, "top_name": "Bob", "top_salary": "$1,200"},
    "download": {"font_count": 2, "font_names": ["otf", "ttf"]},
}


def get(url: str) -> str:
    return SOURCES[url]


def final(answer: Any, trace: list[dict[str, Any]], pages: list[str], ready_ms: Any = None) -> str:
    body = json.dumps({"answer": answer, "ready_ms": ready_ms, "pages_used": pages, "trace": trace})
    return f"Done.\n```json\n{{}}\n```\nResult:\n```json\n{body}\n```"


def test_truth_from_the_sources(bench: ModuleType) -> None:
    assert bench.truth(get) == TRUTH


def test_truth_stops_at_max_pages(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    looping = QUOTE.format("Albert Einstein") + '<li class="next"><a href="/">Next</a>'
    monkeypatch.setattr(bench, "MAX_PAGES", 3)
    assert bench.truth_multipage(lambda url: looping)["einstein_pages"] == [1, 2, 3]
    assert bench._salary("n/a") == 0


def test_fetch_sends_a_plain_get(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Answer(io.BytesIO):
        def __enter__(self) -> Answer:
            return self

        def __exit__(self, *_: object) -> None:
            self.close()

    def urlopen(request: Any, timeout: float) -> Answer:
        seen["url"] = request.full_url
        seen["agent"] = request.get_header("User-agent")
        seen["timeout"] = timeout
        return Answer("é".encode())

    monkeypatch.setattr(bench.urllib.request, "urlopen", urlopen)
    assert bench.fetch("https://example.com/") == "é"
    assert seen == {"url": "https://example.com/", "agent": bench.USER_AGENT, "timeout": bench.TIMEOUT}


def test_prompts_of_both_arms(bench: ModuleType) -> None:
    baseline = bench.prompt("table", "baseline")
    helpers = bench.prompt("table", "helpers")
    assert "https://datatables.net/examples/core/data_sources/ajax.html" in baseline
    assert "Work with the browser tools as you normally would." in baseline
    assert "<helpers>" not in baseline
    assert "/*dfx-bu:tables@" in helpers
    assert "<skill>\n# Page helpers for the platform browser (pilot)" in helpers
    assert helpers.split("Rules:")[0] == baseline.split("Rules:")[0]
    assert '"london_count": <int>' in helpers
    with pytest.raises(KeyError, match="unknown scenario"):
        bench.prompt("nope", "baseline")
    with pytest.raises(KeyError, match="unknown arm"):
        bench.prompt("table", "nope")


def test_committed_prompts_and_truth_are_current(bench: ModuleType, tmp_path: Path) -> None:
    for scenario in bench.SCENARIOS:
        for arm in bench.ARMS:
            committed = (bench.HERE / "bench" / "prompts" / f"{scenario}-{arm}.md").read_text("utf-8")
            assert committed == bench.prompt(scenario, arm)
    truth = json.loads((bench.HERE / "bench" / "truth.json").read_text("utf-8"))
    assert set(truth) == set(bench.SCENARIOS)


def test_write_prompts(bench: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "helpers.json").write_text(
        json.dumps({"helpers": {"text": {"template": "/*dfx-bu:text@00000000*/x"}}}), encoding="utf-8"
    )
    (tmp_path / "SKILL.md").write_text("skill text\n", encoding="utf-8")
    paths = bench.write_prompts(tmp_path)
    assert [p.name for p in paths] == [f"{s}-{a}.md" for s in bench.SCENARIOS for a in bench.ARMS]
    assert "text: /*dfx-bu:text@00000000*/x" in (tmp_path / "bench" / "prompts" / "table-helpers.md").read_text()


def test_final_json(bench: ModuleType) -> None:
    assert bench.final_json(final({"a": 1}, [], [])) == {
        "answer": {"a": 1},
        "ready_ms": None,
        "pages_used": [],
        "trace": [],
    }
    assert bench.final_json("no block") is None
    assert bench.final_json("```json\n{broken\n```") is None
    assert bench.final_json("```json\n[1]\n```") is None


def test_correct(bench: ModuleType) -> None:
    expected = TRUTH["download"]
    assert bench.correct(expected, {"font_count": 2, "font_names": [" TTF ", "otf"]}) == (2, 2)
    assert bench.correct(expected, {"font_count": 3}) == (0, 2)
    assert bench.correct(expected, None) == (0, 2)
    assert bench.correct(expected, {"font_count": 2, "font_names": ["otf", "otf", "ttf"]}) == (2, 2)
    assert bench.correct({"x": [1, "a", [2, "b"]]}, {"x": [[" B", 2], "A", 1]}) == (1, 1)
    assert bench.correct({"x": [1, "a"]}, {"x": [1, {"a": 1}]}) == (0, 1)


def test_coverage(bench: ModuleType) -> None:
    trace = [
        {"seq": 1, "tool": "browser_navigate", "url": "https://www.quotes.test/", "helper": None},
        {"seq": 2, "tool": "browser_evaluate", "url": "https://www.quotes.test/", "helper": "items"},
        {"seq": 4, "tool": "mcp__platform__browser_evaluate", "url": "https://quotes.test/page/2/", "helper": None},
        {"seq": "x", "tool": "browser_navigate", "url": None},
        "junk",
    ]
    pages = ["https://quotes.test", "https://quotes.test/page/2", "https://quotes.test/page/3/", 7]
    assert bench.coverage({"trace": trace, "pages_used": pages}) == {
        "pages_used": 3,
        "pages_recorded": 2,
        "pages_missing": ["https://quotes.test/page/3/"],
        "calls": 4,
        "seq_gaps": [3],
        "evaluate_calls": 2,
        "helper_calls": 1,
    }
    assert bench.coverage({}) == {
        "pages_used": 0,
        "pages_recorded": 0,
        "pages_missing": [],
        "calls": 0,
        "seq_gaps": [],
        "evaluate_calls": 0,
        "helper_calls": 0,
    }


def runs_file(tmp_path: Path) -> Path:
    trace = [{"seq": 1, "tool": "browser_navigate", "url": "https://www.iana.org/x", "helper": None}]
    runs = {
        "model": "claude-test",
        "truth": TRUTH,
        "runs": [
            {
                "scenario": "download",
                "arm": "baseline",
                "session_id": "s1",
                "final_text": final(TRUTH["download"], trace, ["https://www.iana.org/x"], ready_ms=11500),
                "finished_at": "2026-12-02T11:01:01.500Z",
                "usage": {
                    "created_at": "2026-12-02T11:00:00.000Z",
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "cache_read_tokens": 100,
                    "cache_write_tokens": 50,
                    "cost_micro_usd": 123000,
                    "requests": 4,
                },
            },
            {"scenario": "table", "arm": "helpers", "final_text": "gave up", "finished_at": 5},
            {
                "scenario": "table",
                "arm": "baseline",
                "final_text": final({}, [], [], ready_ms=True),
                "finished_at": "2026-12-02T11:00:10Z",
                "usage": {"created_at": "2026-12-02T11:00:00Z"},
            },
        ],
    }
    path = tmp_path / "runs.json"
    path.write_text(json.dumps(runs), encoding="utf-8")
    return path


def test_score_and_report(bench: ModuleType, tmp_path: Path) -> None:
    runs = json.loads(runs_file(tmp_path).read_text())
    rows = bench.score(runs, TRUTH)
    assert rows[0]["success"] is True
    assert rows[0]["fields"] == "2/2"
    assert rows[0]["coverage"]["pages_recorded"] == 1
    assert rows[1]["success"] is False
    assert rows[1]["runtime_s"] is None
    text = bench.report(rows, "claude-test")
    assert text.startswith("Model of every run: `claude-test`.")
    assert rows[0]["runtime_s"] == 61.5
    assert rows[0]["vm_start_s"] == 11.5
    assert rows[0]["net_s"] == 50.0
    assert rows[2]["runtime_s"] == 10.0
    assert rows[2]["vm_start_s"] is None
    assert rows[2]["net_s"] is None
    usage = "| 4 | 10 | 5 | 100 | 50 | 0.12 |"
    assert f"| download | baseline | yes | 2/2 | 61.50 | 11.50 | 50.00 {usage} 1 | 0 (0) | 1/1 | 0 |" in text
    na = " | ".join(["n/a"] * 9)
    assert f"| table | helpers | no | 0/3 | {na} | 0 | 0 (0) | 0/0 | 0 |" in text


def test_main(
    bench: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.main(["truth"], get) == 0
    assert json.loads(capsys.readouterr().out) == TRUTH
    assert bench.main(["prompt", "download", "baseline"], get) == 0
    assert "media-types.xhtml" in capsys.readouterr().out
    assert bench.main(["prompt", "download", "x"], get) == 2
    assert "unknown arm" in capsys.readouterr().err
    assert bench.main(["report", str(runs_file(tmp_path))], get) == 0
    assert "| download | baseline | yes |" in capsys.readouterr().out
    monkeypatch.setattr(bench, "write_prompts", lambda: [bench.HERE / "bench" / "prompts" / "a.md"])
    assert bench.main(["prompts"], get) == 0
    assert capsys.readouterr().out.strip() == str(Path("bench/prompts/a.md"))
    assert bench.main([], get) == 2
    assert "usage: bench.py" in capsys.readouterr().err


def test_the_script_entry_point(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["bench.py"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(bench.HERE / "bench.py"), run_name="__main__")
    assert stopped.value.code == 2
