"""build.py of the Browser Use pilot: parsing helpers.js, the expressions, their record header and dist/."""

from __future__ import annotations

import hashlib
import json
import runpy
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.no_pg

EXPECTED = {"downloads", "items", "links", "page_info", "pager", "tables", "text"}

SMALL = """\
// header comment
// @shared clip
const clip = (s) => s;
// @end
// @helper one uses=clip
// Returns its argument.
async (a) => {

  return clip(a);
}
// @end
"""


def test_every_helper_is_built_with_a_header_inside_the_record_limit(build: ModuleType) -> None:
    helpers = build.load()
    assert set(helpers) == EXPECTED
    for name, helper in helpers.items():
        expression = helper.expression({"selector": "main"})
        assert build.identify(expression) == (name, helper.sha8)
        header = expression.split("*/", 1)[0] + "*/"
        assert len(header) < build.RECORD_TEXT_LIMIT
        assert helper.doc
        inner = helper.template.split("*/", 1)[1]
        assert hashlib.sha256(inner.encode()).hexdigest()[:8] == helper.sha8


def test_helpers_carry_only_the_shared_functions_they_name(build: ModuleType) -> None:
    helpers = build.load()
    assert "const shown" not in helpers["page_info"].template
    assert "const clip" in helpers["page_info"].template
    assert "const shown" in helpers["pager"].template
    assert "const root" not in helpers["pager"].template
    assert "const root" in helpers["tables"].template
    assert "const count" in helpers["tables"].template
    assert "const url" not in helpers["tables"].template
    assert "const url" in helpers["downloads"].template


def test_small_source_parses_compacts_and_renders(build: ModuleType) -> None:
    helpers = build.load(SMALL)
    one = helpers["one"]
    assert one.doc == "Returns its argument."
    assert one.template.endswith(
        "(async()=>{\nconst clip = (s) => s;\nreturn(async (a) => {\nreturn clip(a);\n})(__ARGS__)})()"
    )
    assert one.expression().endswith("({})})()")
    assert one.expression({"x": 'a"b</script>é'}).endswith('({"x":"a\\"b</script>\\u00e9"})})()')
    assert build.render(one, None) == one.expression({})


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("// @shared a\nx\n// @end\n// @shared a\ny\n// @end\n", "a is defined twice"),
        ("// @shared a uses=b\nx\n// @end\n", "a shared function names no uses"),
        ("// @bogus a\n", "unknown marker"),
        ("// @helper a\n// only a comment\n// @end\n", "a has no code"),
        ("// @helper a\nx\n// @helper b\n", "inside a"),
        ("// @helper a\nx\n", "a has no // @end"),
        ("// @helper a uses=nope\nx\n// @end\n", "a uses nope, which is not a shared function"),
    ],
)
def test_malformed_sources_are_refused(build: ModuleType, source: str, message: str) -> None:
    with pytest.raises(build.BuildError, match=message):
        build.load(source)


def test_a_helper_too_long_for_browser_evaluate_is_refused(build: ModuleType) -> None:
    body = "x" * (build.EXPRESSION_LIMIT // 2)
    with pytest.raises(build.BuildError, match="too long for browser_evaluate"):
        build.load(f"// @helper big\n{body}\n// @end\n")


def test_arguments_must_be_one_small_object(build: ModuleType) -> None:
    helper = build.load()["links"]
    with pytest.raises(build.BuildError, match="one JSON object"):
        build.render(helper, ["a"])
    with pytest.raises(build.BuildError, match="longer than browser_evaluate accepts"):
        build.render(helper, {"match": "x" * build.EXPRESSION_LIMIT})
    with pytest.raises(ValueError, match="Out of range float"):
        build.render(helper, {"limit": float("nan")})


def test_identify_ignores_foreign_expressions(build: ModuleType) -> None:
    assert build.identify("document.title") is None
    assert build.identify(" /*dfx-bu:text@0123abcd*/x") is None
    assert build.identify("/*dfx-bu:text@0123abcd*/x") == ("text", "0123abcd")


def test_committed_dist_matches_helpers_js(build: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert build.main(["--check"]) == 0
    catalog = json.loads((build.DIST / "helpers.json").read_text("utf-8"))
    assert catalog["schema"] == "dfx-bu-helpers/v1"
    assert set(catalog["helpers"]) == EXPECTED
    assert "## tables" in (build.DIST / "HELPERS.md").read_text("utf-8")


def test_the_script_entry_point_runs_main(build: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["build.py", "--check"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(build.HERE / "build.py"), run_name="__main__")
    assert stopped.value.code == 0


def test_main_writes_checks_and_prints(
    build: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(build, "DIST", tmp_path / "dist")
    monkeypatch.setattr(build, "HERE", tmp_path)
    assert build.main(["--check"]) == 1
    assert "stale: dist/helpers.json, dist/HELPERS.md" in capsys.readouterr().err
    assert build.main([]) == 0
    assert "7 helpers: downloads@" in capsys.readouterr().out
    assert build.main(["--check"]) == 0
    (tmp_path / "dist" / "HELPERS.md").write_text("changed", encoding="utf-8")
    assert build.main(["--check"]) == 1
    capsys.readouterr()
    assert build.main(["expr", "tables", '{"max_rows": 5}']) == 0
    printed = capsys.readouterr().out.strip()
    assert build.identify(printed)[0] == "tables"
    assert printed.endswith('({"max_rows":5})})()')
    assert build.main(["expr", "page_info"]) == 0
    assert capsys.readouterr().out.strip().endswith("({})})()")
    assert build.main(["expr", "nope"]) == 2
    assert "usage: build.py expr <downloads|" in capsys.readouterr().err
    assert build.main(["--bogus"]) == 2
    assert "usage: build.py [--check" in capsys.readouterr().err
