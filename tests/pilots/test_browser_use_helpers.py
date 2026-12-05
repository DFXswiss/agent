"""The helper expressions of the Browser Use pilot in a real Chromium, called as workvm-browser calls them.

`workvm-browser` runs `browser_evaluate` as `page.evaluate(expression)` and returns the JSON of the value (at most
24000 characters); these tests do the same with local fixture pages (served by a route, no network). They need the
Python package `playwright` (in the `test` extra) and a Chromium: the one of `playwright install chromium`, else a
Chrome or Chromium on the PATH (GitHub's Ubuntu runners have Google Chrome). Without either they are skipped locally;
where the environment variable `CI` is set (GitHub Actions sets it) a missing Chromium fails them instead, so the
coverage gate below cannot pass without running.

`test_every_block_of_every_helper_runs` measures V8 block coverage of the helper code (CDP `Profiler`) over the calls
of `COVERAGE_CALLS` and fails for any block of a helper that never ran.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.no_pg
sync_api = pytest.importorskip("playwright.sync_api")

ORIGIN = "http://fixture.test"
RESULT_LIMIT = 24000
"""`RESULT_LIMIT` of images/workvm/files/usr/local/bin/workvm-browser."""

LONG = "L" * 300
MANY_LINKS = "".join(f'<a href="/item/{i}/{"x" * 40}">Item {i} {"y" * 40}</a>' for i in range(500))
MANY_FILES = f'<a href="/f/long.txt">{LONG}</a>' + "".join(
    f'<a href="/f/{i}/{"x" * 40}.csv">File {i} {"y" * 40}</a>' for i in range(500)
)
MANY_ITEMS = "".join(f'<div class="it"><span>{"z" * 520} {i}</span></div>' for i in range(300))
BIG_ROWS = "".join(f"<tr><td>{'c' * 250}</td><td>{i}</td></tr>" for i in range(300))

PAGES = {
    "/article": f"""<!doctype html><title>Article</title><body>
<nav><a href="/home">Home</a></nav>
<main>
  <h1>Main   title</h1>
  <p>First <b>paragraph</b>.</p>
  <p>First paragraph.</p>
  <p> </p>
  <div><div>Nested leaf</div></div>
  <ul><li>one</li><li>two</li></ul>
  <p style="display:none">hidden text</p>
  <script>var x = 1;</script>
  <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
  <span>loose span</span>
  <svg width="10" height="10"><text>icon</text></svg><math><mi>x</mi></math>
  <div>Before <p>inside</p> after</div>
  <ul><li>Parent item<ul><li>child</li></ul></li></ul>
  <a href="/a">Alpha</a> <a href="/a">Alpha</a> <a href="https://other.test/x">Other site</a>
  <a href="/hidden" style="display:none">Hidden link</a>
  <a href="/b" aria-label="Bravo label"></a>
  <a href="/t" title="Tango title"></a>
  <a href="/long">{LONG}</a>
  <h2>Files</h2>
  <a href="/data/report.csv">Report CSV</a>
  <a href="/data/archive.ZIP">Archive</a>
  <a href="/get?id=1" download>Generated</a>
  <a href="/data/titled.json" title="Titled JSON"></a>
  <a href="/page.html">Page</a>
  <a href="/data/noext">No extension</a>
</main></body>""",
    "/tables": """<!doctype html><title>Tables</title><body>
<table id="t1"><caption>People</caption>
  <thead><tr><th colspan="2">group</th></tr><tr><th>Name</th><th>Office</th></tr></thead>
  <tbody><tr><td>Ann</td><td>London</td></tr><tr style="display:none"><td>Ghost</td><td>Nowhere</td></tr>
  <tr><td>Bob</td><td>Tokyo</td></tr><tr><td></td><td></td></tr></tbody>
  <tfoot><tr><td>Total</td><td>2</td></tr></tfoot></table>
<table><tr><th>K</th><th>V</th></tr><tr><td>a</td><td>1</td></tr><tr><td>b</td><td>2</td></tr></table>
<table><tr><td>x</td><td>y</td></tr></table>
<table></table>
<table style="display:none"><tr><td>invisible</td></tr></table>
</body>""",
    "/big-table": f"<!doctype html><title>Big</title><body><table><tr><th>C</th><th>N</th></tr>{BIG_ROWS}</table>"
    f"<table><tr><td>second</td></tr></table></body>",
    "/svg": """<!doctype html><title>Svg</title><body><main>
<svg width="40" height="20"><a href="/s.csv"><text x="0" y="15">svg link</text></a></svg>
<a href="/h.csv" style="display:none">hidden file</a><a href="/v.csv">visible file</a>
<div class="it" style="display:none">hidden item</div><div class="it">visible item</div>
<button aria-label="Next"></button></main></body>""",
    "/contents": """<!doctype html><title>Contents</title><body><main>
<div class="q" style="display:contents"><span class="t">Quote A</span></div>
<div class="q"><span class="t">Quote B</span></div>
<ul style="display:contents"><li>li</li></ul>
<table style="display:contents"><tr><td>c</td></tr></table>
<a href="/c.csv" style="display:contents">contents file</a>
<button style="display:contents">Next</button>
<div id="cw" style="display:contents">w</div>
<div style="display:none"><div class="q" style="display:contents"><span class="t">Hidden C</span></div></div>
</main></body>""",
    "/huge": f"<!doctype html><title>{'T' * 30000}</title><body>"
    f'<a rel="next" href="/n?q={"x" * 30000}">2</a><a rel="prev" href="/p1">1</a></body>',
    "/many-tables": "<!doctype html><title>Tables</title><body>"
    + "".join(
        "<table><thead><tr>" + "".join(f"<th>{'h' * 40} {i}.{j}</th>" for j in range(6)) + "</tr></thead></table>"
        for i in range(150)
    )
    + "</body>",
    "/items": """<!doctype html><title>Items</title><body><div id="list">
<div class="q"><span class="t">To be</span><a class="by" href="/author/1">Ann</a>
<a class="tag">x</a><a class="tag">y</a></div>
<div class="q"><span class="t">Not to be</span><a class="tag">z</a></div>
<div class="q"><span class="t">Third</span></div>
</div><img class="pic" src="/p.png"></body>""",
    "/many": f"<!doctype html><title>Many</title><body>{MANY_LINKS}{MANY_FILES}{MANY_ITEMS}</body>",
    "/escapes": "<!doctype html><title>Escapes</title><body>"
    + "".join(f"<p>{i}{chr(34) * 399}</p>" for i in range(60))
    + "</body>",
    "/pager-rel": """<!doctype html><title>P</title><link rel="prev" href="/p0">
<body><a rel="next" href="/p2">2</a></body>""",
    "/pager-text": """<!doctype html><title>P</title><body>
<a href="/hidden-next" style="display:none">Next</a><a href="/p3">Next →</a><a href="/p1">« </a></body>""",
    "/pager-buttons": """<!doctype html><title>P</title><body>
<button aria-label="Next"></button><button title="Previous"></button></body>""",
    "/pager-disabled": """<!doctype html><title>P</title><body>
<button disabled>Next</button><a href="/p1" aria-disabled="true">Previous</a></body>""",
    "/pager-class": """<!doctype html><title>P</title><body><a href="/p9" class="next disabled">Next</a></body>""",
    "/pager-none": """<!doctype html><title>P</title><body><span>Next</span>
<button>A button whose label is much longer than forty characters</button></body>""",
    "/pager-parent": """<!doctype html><title>P</title><body><ul>
<li class="disabled"><a href="#">Next</a></li><li><a href="#top">Previous</a></li></ul></body>""",
    "/pager-script": """<!doctype html><title>P</title><body>
<a href="javascript:void(0)">Next</a><a href="mailto:pages@fixture.test">Previous</a></body>""",
    "/pager-rel-disabled": """<!doctype html><title>P</title><body>
<span aria-disabled="true"><a rel="next" href="/p2">2</a></span></body>""",
    "/broken": """<!doctype html><title>Broken</title><body><main>
<a href="http://[::1/a.csv">broken file</a><a href="/ok.csv">ok file</a>
<div class="it"><a class="l" href="http://[::1/x">bad</a></div><div class="it"><a class="l" href="/good">good</a></div>
</main></body>""",
    "/repeat": """<!doctype html><title>Repeat</title><body><main>
<table><tr><td>a</td></tr><tr><td>a</td></tr></table><ul><li>x</li><li>x</li></ul><p>same</p><p>same</p>
</main></body>""",
    "/long": "<!doctype html><title>Long</title><body>"
    + "".join(f"<p>Paragraph number {i} with some words in it.</p>" for i in range(600))
    + "</body>",
}


def launch(playwright: Any) -> Any:
    try:
        return playwright.chromium.launch()
    except sync_api.Error:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            path = shutil.which(name)
            if path:
                return playwright.chromium.launch(executable_path=path)
    if os.environ.get("CI"):
        pytest.fail("no Chromium in CI: the helper tests and their coverage gate must run")
    pytest.skip("no Chromium: run `playwright install chromium` or install Chrome")


@pytest.fixture(scope="module")
def page() -> Iterator[Any]:
    with sync_api.sync_playwright() as playwright:
        browser = launch(playwright)
        tab = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()

        def serve(route: Any) -> None:
            path = route.request.url.removeprefix(ORIGIN).split("?")[0]
            if path in PAGES:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGES[path])
            else:
                route.fulfill(status=404, content_type="text/plain", body="missing")

        tab.route(f"{ORIGIN}/**", serve)
        yield tab
        browser.close()


def go(page: Any, path: str) -> None:
    if page.url != ORIGIN + path:
        page.goto(ORIGIN + path)


def size(value: Any) -> int:
    """Characters of the JSON that browser_evaluate returns (JSON.stringify: compact, not ASCII-escaped)."""
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False))


def run(page: Any, build: ModuleType, path: str, name: str, args: dict[str, Any] | None = None) -> Any:
    go(page, path)
    value = page.evaluate(build.load()[name].expression(args))
    assert size(value) <= 20000 < RESULT_LIMIT
    return value


def test_page_info(page: Any, build: ModuleType) -> None:
    info = run(page, build, "/long", "page_info")
    assert info["url"] == f"{ORIGIN}/long"
    assert info["title"] == "Long"
    assert info["ready"] == "complete"
    assert (info["w"], info["h"], info["sx"], info["sy"]) == (1280, 800, 0, 0)
    assert info["ph"] > info["h"]


def test_there_is_no_waiting_helper(build: ModuleType) -> None:
    """Waiting for a page state is the job of the existing tool browser_wait (REVIEW.md: use what already exists)."""
    assert "wait_for" not in build.load()


def test_shown_without_check_visibility(page: Any, build: ModuleType) -> None:
    page.goto(f"{ORIGIN}/svg")
    page.evaluate("Element.prototype.checkVisibility = undefined")
    items = page.evaluate(build.load()["items"].expression({"item": ".it", "fields": {"t": ""}}))
    assert items == {"items": [{"t": "visible item"}], "truncated": False}


def test_wrong_limits_give_the_default(page: Any, build: ModuleType) -> None:
    """A limit below 1 or not a number gives the default: it never cuts rows from the end or empties a list."""
    whole = run(page, build, "/long", "text")
    assert (whole["chars"], whole["truncated"]) == (6000, True)
    for bad in (-3, 0, "x", None, 0.5, True, False, [5], {"n": 5}):
        people = run(page, build, "/tables", "tables", {"index": 0, "max_rows": bad})
        assert (people["tables"][0]["rows"], people["truncated"]) == ([["Ann", "London"], ["Bob", "Tokyo"]], False)
        assert run(page, build, "/long", "text", {"max_chars": bad}) == whole
        assert run(page, build, "/article", "links", {"limit": bad})["truncated"] is False
        assert len(run(page, build, "/items", "items", {"item": ".q", "limit": bad})["items"]) == 3
        assert run(page, build, "/article", "downloads", {"limit": bad})["truncated"] is False
    assert len(run(page, build, "/tables", "tables", {"index": 1, "max_rows": 1.9})["tables"][0]["rows"]) == 1
    assert len(run(page, build, "/tables", "tables", {"index": 1, "max_rows": "1"})["tables"][0]["rows"]) == 1


def test_a_link_that_does_not_parse_breaks_no_helper(page: Any, build: ModuleType) -> None:
    ok = {"text": "ok file", "href": f"{ORIGIN}/ok.csv"}
    assert run(page, build, "/broken", "downloads")["downloads"] == [{**ok, "ext": "csv"}]
    assert run(page, build, "/broken", "links", {"same_origin": True})["links"] == [
        ok,
        {"text": "good", "href": f"{ORIGIN}/good"},
    ]
    assert len(run(page, build, "/broken", "links")["links"]) == 4
    items = run(page, build, "/broken", "items", {"item": ".it", "fields": {"l": ".l@href"}})["items"]
    assert items == [{"l": None}, {"l": f"{ORIGIN}/good"}]


def test_a_selector_that_names_the_table_reads_it(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/tables", "tables", {"selector": "#t1"})
    assert [(t["index"], t["id"], t["total_rows"]) for t in result["tables"]] == [(0, "t1", 2)]


def test_text_keeps_repeated_rows_and_items(page: Any, build: ModuleType) -> None:
    assert run(page, build, "/repeat", "text")["text"].split("\n") == ["| a |", "| a |", "- x", "- x", "same"]


def test_text(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/article", "text")
    lines = result["text"].split("\n")
    assert lines[:5] == ["# Main title", "First paragraph.", "Nested leaf", "- one", "- two"]
    assert "| A | B |" in lines
    assert "| 1 | 2 |" in lines
    assert "loose span" in lines
    assert "undefined" not in result["text"]
    assert "icon" not in result["text"]
    assert lines[lines.index("Before") : lines.index("Before") + 3] == ["Before", "inside", "after"]
    assert lines[lines.index("Parent item") + 1] == "- child"
    assert "Bravo label" not in result["text"]
    assert "hidden text" not in result["text"]
    assert "var x" not in result["text"]
    assert "Home" not in result["text"]
    assert result["truncated"] is False
    assert result["chars"] == len(result["text"])
    assert result["title"] == "Article"
    assert run(page, build, "/article", "text", {"selector": "body"})["text"].startswith("Home")
    assert run(page, build, "/article", "text", {"selector": "h1"})["text"] == "# Main title"
    long = run(page, build, "/long", "text", {"max_chars": 500})
    assert (long["chars"], long["truncated"]) == (500, True)
    assert run(page, build, "/long", "text", {"max_chars": 10**9})["chars"] == 16000


def test_text_keeps_its_json_within_the_limit(page: Any, build: ModuleType) -> None:
    escaped = run(page, build, "/escapes", "text", {"max_chars": 16000})
    assert escaped["truncated"] is True
    assert 15000 < size(escaped) <= 20000
    assert escaped["chars"] > 7000


def test_a_missing_selector_fails_in_the_page(page: Any, build: ModuleType) -> None:
    with pytest.raises(sync_api.Error, match="no element matches #nope"):
        run(page, build, "/article", "text", {"selector": "#nope"})


def test_links(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/article", "links")
    links = result["links"]
    texts = [link["text"] for link in links]
    assert result["truncated"] is False
    assert texts.count("Alpha") == 1
    assert "Hidden link" not in texts
    assert "Home" not in texts
    assert {"text": "Bravo label", "href": f"{ORIGIN}/b"} in links
    assert {"text": "Tango title", "href": f"{ORIGIN}/t"} in links
    assert {"text": "L" * 119 + "…", "href": f"{ORIGIN}/long"} in links
    assert run(page, build, "/article", "links", {"match": "OTHER"})["links"] == [
        {"text": "Other site", "href": "https://other.test/x"}
    ]
    assert run(page, build, "/article", "links", {"match": "/data/report"})["links"][0]["text"] == "Report CSV"
    same = run(page, build, "/article", "links", {"same_origin": True})["links"]
    assert all(link["href"].startswith(ORIGIN) for link in same)
    two = run(page, build, "/article", "links", {"limit": 2})
    assert (len(two["links"]), two["truncated"]) == (2, True)
    assert run(page, build, "/article", "links", {"selector": "nav"})["links"] == [
        {"text": "Home", "href": f"{ORIGIN}/home"}
    ]
    many = run(page, build, "/many", "links", {"limit": 500, "match": "/item/"})
    assert many["truncated"] is True
    assert 50 < len(many["links"]) < 500


def test_tables(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/tables", "tables")
    assert result["truncated"] is False
    tables = result["tables"]
    assert [t["index"] for t in tables] == [0, 1, 2, 3]
    people, keys, bare, empty = tables
    assert people == {
        "index": 0,
        "id": "t1",
        "caption": "People",
        "headers": ["Name", "Office"],
        "rows": [["Ann", "London"], ["Bob", "Tokyo"]],
        "total_rows": 2,
    }
    assert keys["headers"] == ["K", "V"]
    assert keys["rows"] == [["a", "1"], ["b", "2"]]
    assert (keys["id"], keys["caption"]) == (None, None)
    assert (bare["headers"], bare["rows"]) == ([], [["x", "y"]])
    assert (empty["headers"], empty["rows"], empty["total_rows"]) == ([], [], 0)
    cut = run(page, build, "/tables", "tables", {"index": 1, "max_rows": 1})
    one = cut["tables"]
    assert cut["truncated"] is True
    assert len(one) == 1
    assert one[0]["rows"] == [["a", "1"]]
    assert one[0]["total_rows"] == 2
    assert run(page, build, "/tables", "tables", {"index": 9})["tables"] == []


def test_tables_keep_their_json_within_the_limit(page: Any, build: ModuleType) -> None:
    big = run(page, build, "/big-table", "tables", {"max_rows": 1000})
    assert big["truncated"] is True
    first = big["tables"][0]
    assert first["total_rows"] == 300
    assert 20 < len(first["rows"]) < 300
    assert first["rows"][0][0].endswith("…")
    assert len(big["tables"]) in (1, 2)
    assert size(big) > 19000
    many = run(page, build, "/many-tables", "tables")
    assert many["truncated"] is True
    assert 10 < len(many["tables"]) < 150
    assert [t["index"] for t in many["tables"]] == list(range(len(many["tables"])))


def test_items(page: Any, build: ModuleType) -> None:
    fields = {"text": ".t", "author": ".by", "link": ".by@href", "tags": ".tag*", "self": "", "all": "*"}
    result = run(page, build, "/items", "items", {"item": ".q", "fields": fields})
    items = result["items"]
    assert result["truncated"] is False
    assert items[0] == {
        "text": "To be",
        "author": "Ann",
        "link": f"{ORIGIN}/author/1",
        "tags": ["x", "y"],
        "self": "To beAnn xy",
        "all": ["To beAnn xy"],
    }
    assert (items[1]["author"], items[1]["link"], items[1]["tags"]) == (None, None, ["z"])
    assert items[2]["tags"] == []
    one = run(page, build, "/items", "items", {"item": ".q", "fields": {"t": ".t"}, "limit": 1})
    assert (one["items"], one["truncated"]) == ([{"t": "To be"}], True)
    assert run(page, build, "/items", "items", {"item": ".q"})["items"] == [{}, {}, {}]
    fields = {"src": "@src", "cls": "@class", "x": "@alt"}
    pics = run(page, build, "/items", "items", {"item": ".pic", "fields": fields})
    assert pics["items"] == [{"src": f"{ORIGIN}/p.png", "cls": "pic", "x": None}]
    many = run(page, build, "/many", "items", {"item": ".it", "fields": {"t": "span"}, "limit": 1000})
    assert many["truncated"] is True
    assert 10 < len(many["items"]) < 300
    assert many["items"][0]["t"].endswith("…")


def test_pager(page: Any, build: ModuleType) -> None:
    none = {"next": None, "prev": None, "next_control": False, "prev_control": False}
    assert run(page, build, "/pager-rel", "pager") == {
        "next": f"{ORIGIN}/p2",
        "prev": f"{ORIGIN}/p0",
        "next_control": True,
        "prev_control": True,
    }
    assert run(page, build, "/pager-text", "pager") == {
        "next": f"{ORIGIN}/p3",
        "prev": f"{ORIGIN}/p1",
        "next_control": True,
        "prev_control": True,
    }
    assert run(page, build, "/pager-buttons", "pager") == {
        "next": None,
        "prev": None,
        "next_control": True,
        "prev_control": True,
    }
    assert run(page, build, "/pager-disabled", "pager") == none
    assert run(page, build, "/pager-class", "pager") == none
    assert run(page, build, "/pager-none", "pager") == none
    assert run(page, build, "/pager-rel-disabled", "pager") == none
    assert run(page, build, "/pager-script", "pager") == {
        "next": None,
        "prev": None,
        "next_control": True,
        "prev_control": True,
    }
    assert run(page, build, "/pager-parent", "pager") == {
        "next": None,
        "prev": None,
        "next_control": False,
        "prev_control": True,
    }


def test_downloads(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/article", "downloads")
    assert result["truncated"] is False
    assert result["downloads"] == [
        {"text": "Report CSV", "href": f"{ORIGIN}/data/report.csv", "ext": "csv"},
        {"text": "Archive", "href": f"{ORIGIN}/data/archive.ZIP", "ext": "zip"},
        {"text": "Generated", "href": f"{ORIGIN}/get?id=1", "ext": None},
        {"text": "Titled JSON", "href": f"{ORIGIN}/data/titled.json", "ext": "json"},
    ]
    assert run(page, build, "/article", "downloads", {"ext": ["HTML"]})["downloads"] == [
        {"text": "Generated", "href": f"{ORIGIN}/get?id=1", "ext": None},
        {"text": "Page", "href": f"{ORIGIN}/page.html", "ext": "html"},
    ]
    assert run(page, build, "/article", "downloads", {"match": "archive"})["downloads"][0]["ext"] == "zip"
    assert run(page, build, "/article", "downloads", {"match": "nothing-matches"})["downloads"] == []
    first = run(page, build, "/article", "downloads", {"limit": 1})
    assert (len(first["downloads"]), first["truncated"]) == (1, True)
    many = run(page, build, "/many", "downloads", {"limit": 500})
    assert many["truncated"] is True
    assert 50 < len(many["downloads"]) < 500


def test_svg_links_and_hidden_elements_are_left_out(page: Any, build: ModuleType) -> None:
    visible = {"text": "visible file", "href": f"{ORIGIN}/v.csv"}
    assert run(page, build, "/svg", "links")["links"] == [visible]
    assert run(page, build, "/svg", "links", {"same_origin": True})["links"] == [visible]
    assert run(page, build, "/svg", "downloads")["downloads"] == [{**visible, "ext": "csv"}]
    items = run(page, build, "/svg", "items", {"item": ".it", "fields": {"t": ""}})
    assert items == {"items": [{"t": "visible item"}], "truncated": False}
    assert run(page, build, "/svg", "pager")["next_control"] is True


def test_display_contents_counts_as_visible(page: Any, build: ModuleType) -> None:
    text = run(page, build, "/contents", "text")["text"].split("\n")
    assert "Quote A" in text
    assert "- li" in text
    assert "Hidden C" not in text
    items = run(page, build, "/contents", "items", {"item": ".q", "fields": {"t": ".t"}})["items"]
    assert items == [{"t": "Quote A"}, {"t": "Quote B"}]
    assert run(page, build, "/contents", "tables")["tables"][0]["rows"] == [["c"]]
    assert run(page, build, "/contents", "links", {"match": "contents"})["links"][0]["text"] == "contents file"
    assert run(page, build, "/contents", "downloads")["downloads"][0]["href"] == f"{ORIGIN}/c.csv"
    assert run(page, build, "/contents", "pager")["next_control"] is True


def test_long_urls_and_titles_stay_within_the_limit(page: Any, build: ModuleType) -> None:
    info = run(page, build, "/huge", "page_info")
    assert (len(info["title"]), info["title"][-1]) == (500, "…")
    pager = run(page, build, "/huge", "pager")
    assert pager == {"next": None, "prev": f"{ORIGIN}/p1", "next_control": True, "prev_control": True}


# -- block coverage of the helper code ---------------------------------------------------------------------------

Call = tuple[str, str, dict[str, Any] | None]

COVERAGE_CALLS: list[Call] = [
    ("/long", "page_info", None),
    ("/huge", "page_info", None),
    ("/huge", "pager", None),
    ("/contents", "text", None),
    ("/contents", "items", {"item": ".q", "fields": {"t": ".t"}}),
    ("/contents", "tables", None),
    ("/contents", "links", None),
    ("/contents", "downloads", None),
    ("/contents", "pager", None),
    ("/pager-parent", "pager", None),
    ("/pager-rel-disabled", "pager", None),
    ("/pager-script", "pager", None),
    ("/tables", "tables", {"index": 1, "max_rows": True}),
    ("/broken", "downloads", None),
    ("/broken", "links", {"same_origin": True}),
    ("/broken", "items", {"item": ".it", "fields": {"l": ".l@href"}}),
    ("/repeat", "text", None),
    ("/tables", "tables", {"selector": "#t1", "max_rows": -3}),
    ("/long", "text", {"max_chars": -5}),
    ("/article", "text", None),
    ("/article", "text", {"selector": "#nope"}),
    ("/tables", "text", None),
    ("/long", "text", {"max_chars": 500}),
    ("/escapes", "text", {"max_chars": 16000}),
    ("/article", "links", None),
    ("/article", "links", {"match": "other"}),
    ("/article", "links", {"match": "/data/report"}),
    ("/article", "links", {"same_origin": True, "limit": 2}),
    ("/many", "links", {"limit": 500, "match": "/item/"}),
    ("/article", "links", {"selector": "nav"}),
    ("/article", "links", {"selector": "#nope"}),
    ("/tables", "tables", None),
    ("/tables", "tables", {"selector": "body"}),
    ("/tables", "tables", {"selector": "#nope"}),
    ("/tables", "tables", {"index": 1, "max_rows": 1}),
    ("/big-table", "tables", {"max_rows": 1000}),
    ("/many-tables", "tables", None),
    ("/items", "items", {"item": ".q", "fields": {"t": ".t", "a": ".by", "l": ".by@href", "g": ".tag*", "s": "*"}}),
    ("/items", "items", {"item": ".pic", "fields": {"src": "@src", "cls": "@class", "x": "@alt", "self": ""}}),
    ("/items", "items", {"item": ".q", "limit": 1, "selector": "#list"}),
    ("/items", "items", {"item": ".q", "selector": "#nope"}),
    ("/many", "items", {"item": ".it", "fields": {"t": "span"}, "limit": 1000}),
    ("/pager-rel", "pager", None),
    ("/pager-text", "pager", None),
    ("/pager-buttons", "pager", None),
    ("/pager-disabled", "pager", None),
    ("/pager-class", "pager", None),
    ("/pager-none", "pager", None),
    ("/svg", "pager", None),
    ("/svg", "links", {"same_origin": True}),
    ("/svg", "items", {"item": ".it", "fields": {"t": ""}}),
    ("/svg", "downloads", None),
    ("/article", "downloads", None),
    ("/article", "downloads", {"ext": ["html"], "match": "page|generated"}),
    ("/article", "downloads", {"match": "archive"}),
    ("/article", "downloads", {"limit": 1, "selector": "main"}),
    ("/article", "downloads", {"selector": "#nope"}),
    ("/many", "downloads", {"limit": 500}),
]
FALLBACK_CALLS: list[Call] = [
    ("/article", "links", {"limit": 1}),
    ("/article", "text", None),
    ("/tables", "tables", None),
    ("/pager-text", "pager", None),
    ("/svg", "items", {"item": ".it"}),
    ("/svg", "downloads", None),
]
IGNORED = re.compile(r"[\s;,(){}\[\]]*")
"""V8 reports the closing brace after a return or break as a block of its own; such ranges hold no code."""


def _uncovered(source: str, functions: list[dict[str, Any]], start: int, end: int) -> set[int]:
    """Offsets (relative to start) of [start, end) whose innermost coverage range has count 0."""
    ranges = sorted(
        ((r["startOffset"], r["endOffset"], r["count"]) for f in functions for r in f["ranges"]),
        key=lambda item: item[1] - item[0],
    )
    out = set()
    for offset in range(start, end):
        for low, high, count in ranges:
            if low <= offset < high:
                if count == 0:
                    out.add(offset - start)
                break
    return out


def _snippets(template: str, offsets: set[int]) -> list[str]:
    spans: list[list[int]] = []
    for offset in sorted(offsets):
        if spans and offset == spans[-1][1]:
            spans[-1][1] += 1
        else:
            spans.append([offset, offset + 1])
    texts = (template[low:high] for low, high in spans)
    return [text for text in texts if not IGNORED.fullmatch(text)]


def test_every_block_of_every_helper_runs(page: Any, build: ModuleType) -> None:
    helpers = build.load()
    cdp = page.context.new_cdp_session(page)
    cdp.send("Debugger.enable")
    cdp.send("Profiler.enable")
    cdp.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
    missing: dict[str, set[int]] = {}
    calls = [(call, False) for call in COVERAGE_CALLS] + [(call, True) for call in FALLBACK_CALLS]
    for (path, name, args), fallback in calls:
        page.goto(ORIGIN + path)
        if fallback:
            page.evaluate("Element.prototype.checkVisibility = undefined")
        cdp.send("Profiler.takePreciseCoverage")
        expression = helpers[name].expression(args)
        if (args or {}).get("selector") == "#nope":
            with pytest.raises(sync_api.Error, match="no element matches"):
                page.evaluate(expression)
        else:
            page.evaluate(expression)
        template = helpers[name].template
        code_end = template.index(build.PLACEHOLDER)
        for script in cdp.send("Profiler.takePreciseCoverage")["result"]:
            source = cdp.send("Debugger.getScriptSource", {"scriptId": script["scriptId"]})["scriptSource"]
            start = source.find(f"/*dfx-bu:{name}@")
            if start < 0:
                continue
            gaps = _uncovered(source, script["functions"], start, start + code_end)
            missing[name] = gaps if name not in missing else missing[name] & gaps
    cdp.send("Profiler.stopPreciseCoverage")
    assert set(missing) == set(helpers)
    report = {name: _snippets(helpers[name].template, gaps) for name, gaps in missing.items()}
    assert report == {name: [] for name in helpers}, json.dumps(report, indent=1)
