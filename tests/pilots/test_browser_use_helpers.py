"""The helper expressions of the Browser Use pilot in a real Chromium, called as workvm-browser calls them.

`workvm-browser` runs `browser_evaluate` as `page.evaluate(expression)` and returns the JSON of the value; these tests
do the same with local fixture pages (served by a route, no network). They need the Python package `playwright` with
its Chromium (`pip install playwright && playwright install chromium`) and are skipped without it.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.no_pg
sync_api = pytest.importorskip("playwright.sync_api")

ORIGIN = "http://fixture.test"

PAGES = {
    "/article": """<!doctype html><title>Article</title><body>
<nav><a href="/home">Home</a></nav>
<main>
  <h1>Main   title</h1>
  <p>First <b>paragraph</b>.</p>
  <p>First paragraph.</p>
  <div><div>Nested leaf</div></div>
  <ul><li>one</li><li>two</li></ul>
  <p style="display:none">hidden text</p>
  <script>var x = 1;</script>
  <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
  <span>loose span</span>
  <a href="/a">Alpha</a> <a href="/a">Alpha</a> <a href="https://other.test/x">Other site</a>
  <a href="/hidden" style="display:none">Hidden link</a>
  <a href="/b" aria-label="Bravo label"></a>
  <h2>Files</h2>
  <a href="/data/report.csv">Report CSV</a>
  <a href="/data/archive.ZIP">Archive</a>
  <a href="/get?id=1" download>Generated</a>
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
<table style="display:none"><tr><td>invisible</td></tr></table>
</body>""",
    "/items": """<!doctype html><title>Items</title><body><div id="list">
<div class="q"><span class="t">To be</span><a class="by" href="/author/1">Ann</a>
<a class="tag">x</a><a class="tag">y</a></div>
<div class="q"><span class="t">Not to be</span><a class="tag">z</a></div>
<div class="q"><span class="t">Third</span></div>
</div><img class="pic" src="/p.png"></body>""",
    "/pager-rel": """<!doctype html><title>P</title><link rel="prev" href="/p0">
<body><a rel="next" href="/p2">2</a></body>""",
    "/pager-text": """<!doctype html><title>P</title><body>
<a href="/hidden-next" style="display:none">Next</a><a href="/p3">Next →</a><a href="/p1">« </a></body>""",
    "/pager-disabled": """<!doctype html><title>P</title><body>
<button class="next disabled">Next</button><button aria-disabled="true">Previous</button></body>""",
    "/pager-none": """<!doctype html><title>P</title><body><span>Next</span></body>""",
    "/late": """<!doctype html><title>Late</title><body><div id="ghost" style="display:none">g</div>
<script>setTimeout(() => { const d = document.createElement('div'); d.id = 'late'; d.textContent = 'here';
document.body.append(d); }, 300);</script></body>""",
    "/long": "<!doctype html><title>Long</title><body>"
    + "".join(f"<p>Paragraph number {i} with some words in it.</p>" for i in range(600))
    + "</body>",
}


@pytest.fixture(scope="module")
def page() -> Iterator[Any]:
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        tab = context.new_page()

        def serve(route: Any) -> None:
            path = route.request.url.removeprefix(ORIGIN).split("?")[0]
            if path in PAGES:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGES[path])
            else:
                route.fulfill(status=404, content_type="text/plain", body="missing")

        tab.route(f"{ORIGIN}/**", serve)
        yield tab
        browser.close()


def run(page: Any, build: ModuleType, path: str, name: str, args: dict[str, Any] | None = None) -> Any:
    if page.url != ORIGIN + path:
        page.goto(ORIGIN + path)
    return page.evaluate(build.load()[name].expression(args))


def test_page_info(page: Any, build: ModuleType) -> None:
    info = run(page, build, "/long", "page_info")
    assert info["url"] == f"{ORIGIN}/long"
    assert info["title"] == "Long"
    assert info["ready"] == "complete"
    assert (info["w"], info["h"], info["sx"], info["sy"]) == (1280, 800, 0, 0)
    assert info["ph"] > info["h"]


def test_wait_for(page: Any, build: ModuleType) -> None:
    found = run(page, build, "/late", "wait_for", {"selector": "#late", "timeout_ms": 5000})
    assert found["found"] is True
    assert found["ms"] >= 0
    assert run(page, build, "/late", "wait_for", {"selector": "#ghost"})["found"] is True
    hidden = run(page, build, "/late", "wait_for", {"selector": "#ghost", "visible": True, "timeout_ms": 400})
    assert hidden["found"] is False
    assert hidden["ms"] >= 400
    assert run(page, build, "/late", "wait_for", {"selector": "#late", "visible": True})["found"] is True
    assert run(page, build, "/late", "wait_for", {"selector": "#never", "timeout_ms": -5})["found"] is False
    quick = run(page, build, "/late", "wait_for", {"selector": "#never", "timeout_ms": 0})
    assert quick["found"] is False
    assert quick["ms"] < 1000
    assert run(page, build, "/late", "wait_for", {"selector": "#never", "timeout_ms": "x"})["ms"] < 1000


def test_wait_for_without_check_visibility(page: Any, build: ModuleType) -> None:
    page.goto(f"{ORIGIN}/late")
    page.evaluate("Element.prototype.checkVisibility = undefined")
    expression = build.load()["wait_for"].expression
    assert page.evaluate(expression({"selector": "#ghost", "visible": True, "timeout_ms": 0}))["found"] is False
    page.evaluate("document.getElementById('ghost').style.display = ''")
    assert page.evaluate(expression({"selector": "#ghost", "visible": True}))["found"] is True


def test_text(page: Any, build: ModuleType) -> None:
    result = run(page, build, "/article", "text")
    lines = result["text"].split("\n")
    assert lines[:5] == ["# Main title", "First paragraph.", "Nested leaf", "- one", "- two"]
    assert "| A | B |" in lines
    assert "| 1 | 2 |" in lines
    assert "loose span" in result["text"]
    assert "hidden text" not in result["text"]
    assert "var x" not in result["text"]
    assert "Home" not in result["text"]
    assert result["chars"] == len(result["text"])
    assert result["title"] == "Article"
    whole = run(page, build, "/article", "text", {"selector": "body"})
    assert whole["text"].startswith("Home")
    long = run(page, build, "/long", "text", {"max_chars": 500})
    assert long["chars"] == 500
    assert long["text"].endswith("\n[…truncated]")
    capped = run(page, build, "/long", "text", {"max_chars": 10**9})
    assert capped["chars"] == 20000


def test_text_of_a_missing_selector_fails_in_the_page(page: Any, build: ModuleType) -> None:
    with pytest.raises(sync_api.Error, match="no element matches #nope"):
        run(page, build, "/article", "text", {"selector": "#nope"})


def test_links(page: Any, build: ModuleType) -> None:
    links = run(page, build, "/article", "links")
    texts = [link["text"] for link in links]
    assert texts.count("Alpha") == 1
    assert "Hidden link" not in texts
    assert "Home" not in texts
    assert {"text": "Bravo label", "href": f"{ORIGIN}/b"} in links
    assert run(page, build, "/article", "links", {"match": "OTHER"}) == [
        {"text": "Other site", "href": "https://other.test/x"}
    ]
    assert run(page, build, "/article", "links", {"match": "/data/report"})[0]["text"] == "Report CSV"
    same = run(page, build, "/article", "links", {"same_origin": True})
    assert all(link["href"].startswith(ORIGIN) for link in same)
    assert len(run(page, build, "/article", "links", {"limit": 2})) == 2
    assert run(page, build, "/article", "links", {"selector": "nav"}) == [{"text": "Home", "href": f"{ORIGIN}/home"}]


def test_tables(page: Any, build: ModuleType) -> None:
    tables = run(page, build, "/tables", "tables")
    assert [t["index"] for t in tables] == [0, 1, 2]
    people, keys, bare = tables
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
    assert keys["id"] is None
    assert keys["caption"] is None
    assert bare["headers"] == []
    assert bare["rows"] == [["x", "y"]]
    one = run(page, build, "/tables", "tables", {"index": 1, "max_rows": 1})
    assert len(one) == 1
    assert one[0]["rows"] == [["a", "1"]]
    assert one[0]["total_rows"] == 2
    assert run(page, build, "/tables", "tables", {"index": 9}) == []


def test_items(page: Any, build: ModuleType) -> None:
    fields = {"text": ".t", "author": ".by", "link": ".by@href", "tags": ".tag*", "self": "", "all": "*"}
    items = run(page, build, "/items", "items", {"item": ".q", "fields": fields})
    assert items[0] == {
        "text": "To be",
        "author": "Ann",
        "link": f"{ORIGIN}/author/1",
        "tags": ["x", "y"],
        "self": "To beAnn xy",
        "all": ["To beAnn xy"],
    }
    assert items[1]["author"] is None
    assert items[1]["link"] is None
    assert items[1]["tags"] == ["z"]
    assert items[2]["tags"] == []
    assert run(page, build, "/items", "items", {"item": ".q", "fields": {"t": ".t"}, "limit": 1}) == [{"t": "To be"}]
    assert run(page, build, "/items", "items", {"item": ".q"}) == [{}, {}, {}]
    pics = run(page, build, "/items", "items", {"item": ".pic", "fields": {"src": "@src", "cls": "@class"}})
    assert pics == [{"src": f"{ORIGIN}/p.png", "cls": "pic"}]


def test_pager(page: Any, build: ModuleType) -> None:
    assert run(page, build, "/pager-rel", "pager") == {"next": f"{ORIGIN}/p2", "prev": f"{ORIGIN}/p0"}
    assert run(page, build, "/pager-text", "pager") == {"next": f"{ORIGIN}/p3", "prev": f"{ORIGIN}/p1"}
    assert run(page, build, "/pager-disabled", "pager") == {"next": None, "prev": None}
    assert run(page, build, "/pager-none", "pager") == {"next": None, "prev": None}


def test_downloads(page: Any, build: ModuleType) -> None:
    found = run(page, build, "/article", "downloads")
    assert found == [
        {"text": "Report CSV", "href": f"{ORIGIN}/data/report.csv", "ext": "csv"},
        {"text": "Archive", "href": f"{ORIGIN}/data/archive.ZIP", "ext": "zip"},
        {"text": "Generated", "href": f"{ORIGIN}/get?id=1", "ext": None},
    ]
    assert run(page, build, "/article", "downloads", {"ext": ["HTML"]}) == [
        {"text": "Generated", "href": f"{ORIGIN}/get?id=1", "ext": None},
        {"text": "Page", "href": f"{ORIGIN}/page.html", "ext": "html"},
    ]
    assert run(page, build, "/article", "downloads", {"match": "archive"})[0]["ext"] == "zip"
    assert len(run(page, build, "/article", "downloads", {"limit": 1})) == 1
