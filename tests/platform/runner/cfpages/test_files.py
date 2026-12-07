"""U-RUN-cfpages-files (ADR-524 section 4): the files of a deployment, taken from the work VM as pack tars, checked and
planned - assets with wrangler's keys and content types, the special files as fields, the compiled Functions, the
digest of everything - and every refusal with its remedy."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import pytest

from agent_runner.cfpages import blake3, files
from agent_runner.workvm import sync

from .kit import BUILD, BUNDLE, FUNCTIONS, pack


def _plan(tmp_path: Path, build: dict[str, bytes], functions: dict[str, bytes] | None = None) -> files.Plan:
    dir_tar = pack(tmp_path / "dir.tar", build)
    functions_tar = None if functions is None else pack(tmp_path / "functions.tar", functions)
    return files.plan(dir_tar, functions_tar)


def _refused(tmp_path: Path, build: dict[str, bytes], functions: dict[str, bytes] | None = None) -> str:
    with pytest.raises(files.Refused) as refused:
        _plan(tmp_path, build, functions)
    return refused.value.message


def test_a_build_with_functions_is_planned_as_wrangler_deploys_it(tmp_path: Path) -> None:
    build = {**BUILD, ".DS_Store": b"x", "node_modules/a/b.js": b"x", "functions/api.js": b"x", "a/.DS_Store": b"y"}
    plan = _plan(tmp_path, build, FUNCTIONS)
    assert [asset.path for asset in plan.assets] == ["index.html", "static/css/main.css", "static/js/main.1a2b.js"]
    html, css, js = plan.assets
    assert (html.content_type, css.content_type, js.content_type) == ("text/html", "text/css", "application/javascript")
    expected = blake3.digest(base64.b64encode(BUILD["index.html"]) + b"html").hex()[:32]
    assert html.key == expected
    assert html.sha256 == hashlib.sha256(BUILD["index.html"]).hexdigest()
    assert plan.specials == {name: BUILD[name] for name in ("_headers", "_redirects", "_routes.json")}
    assert (plan.worker_bundle, plan.routing_config, plan.routes_generated) == (
        BUNDLE,
        FUNCTIONS["functions-filepath-routing-config.json"],
        FUNCTIONS["_routes.json"],
    )
    assert plan.bytes == sum(len(BUILD[asset.path]) for asset in plan.assets)
    assert files.read_asset(plan, js) == BUILD["static/js/main.1a2b.js"]
    # the digest names every file of both directories, also the ones that are not deployed
    packs = {"dir": sync.read_pack(tmp_path / "dir.tar"), "functions": sync.read_pack(tmp_path / "functions.tar")}
    assert plan.digest == files.digest_of(packs)
    assert _plan(tmp_path, build, FUNCTIONS).digest == plan.digest
    assert _plan(tmp_path, {**build, "index.html": b"changed"}, FUNCTIONS).digest != plan.digest
    lean = _plan(tmp_path, {"index.html": b"x"})
    assert (lean.worker_bundle, lean.routing_config, lean.routes_generated, lean.specials) == (None, None, None, {})
    only_bundle = _plan(tmp_path, {"index.html": b"x"}, {"_worker.bundle": BUNDLE})
    assert (only_bundle.routing_config, only_bundle.routes_generated) == (None, None)


def test_the_names_wrangler_leaves_out_are_compared_exactly(tmp_path: Path) -> None:
    """As wrangler and the VM's file system: only `.DS_Store`, `node_modules` and a top-level `functions` in exactly
    that spelling stay out; the same names in another case are files the session deploys."""
    kept = {"Functions/app.js": b"a", "Node_Modules/b.js": b"b", "x/.ds_store": b"c", "x/functions/d.js": b"d"}
    left_out = {"functions/api.js": b"x", "a/node_modules/b.js": b"y", "a/.DS_Store": b"z"}
    plan = _plan(tmp_path, {"index.html": b"i", **kept, **left_out})
    assert [asset.path for asset in plan.assets] == sorted(["index.html", *kept])
    # wrangler's patterns match files and directories alike: a file `functions` at the top, a file `node_modules` and
    # a directory `.DS_Store` stay out as well
    alike = {"functions": b"f", "b/node_modules": b"n", "c/.DS_Store/e.txt": b"e"}
    plan = _plan(tmp_path, {"index.html": b"i", **alike})
    assert [asset.path for asset in plan.assets] == ["index.html"]


def test_an_asset_that_changed_on_the_device_is_refused(tmp_path: Path) -> None:
    plan = _plan(tmp_path, {"index.html": b"x"})
    (asset,) = plan.assets
    changed = files.Asset(asset.path, asset.size, "0" * 64, asset.offset, asset.key, asset.content_type)
    with pytest.raises(files.Refused, match="changed on the device"):
        files.read_asset(plan, changed)


@pytest.mark.parametrize(
    ("build", "excluded", "part"),
    [
        (BUILD, ["node_modules/"], "holds entries that cannot be deployed as they are (node_modules/"),
        ({}, None, "holds no file"),
        ({**BUILD, "wrangler.toml": b"name='x'"}, None, "wrangler configuration (wrangler.toml)"),
        ({**BUILD, "sub/WRANGLER.JSONC": b"{}"}, None, "wrangler configuration (sub/WRANGLER.JSONC)"),
        ({**BUILD, ".wrangler/state.json": b"{}"}, None, "wrangler configuration (.wrangler/state.json)"),
        ({**BUILD, "_worker.js": b"export default {}"}, None, "holds a _worker.js"),
        ({**BUILD, "_worker.js/index.js": b"export default {}"}, None, "holds a _worker.js"),
        ({**BUILD, "_routes.json": b"[]"}, None, "_routes.json is no JSON object"),
        ({**BUILD, "_routes.json": b"{"}, None, "_routes.json is no JSON object"),
    ],
)
def test_a_build_that_cannot_be_deployed_is_refused(
    tmp_path: Path, build: dict[str, bytes], excluded: list[str] | None, part: str
) -> None:
    dir_tar = pack(tmp_path / "dir.tar", build, excluded=excluded)
    with pytest.raises(files.Refused) as refused:
        files.plan(dir_tar, None)
    assert part in refused.value.message


def test_many_left_out_entries_are_named_in_part(tmp_path: Path) -> None:
    dir_tar = pack(tmp_path / "dir.tar", BUILD, excluded=[f"link-{index}" for index in range(7)])
    with pytest.raises(files.Refused) as refused:
        files.plan(dir_tar, None)
    assert "link-0, link-1, link-2, link-3, link-4 and 2 more" in refused.value.message
    assert "/workspace/deploy" in refused.value.message


@pytest.mark.parametrize(
    ("functions", "part"),
    [
        ({**FUNCTIONS, "index.js": b"x"}, "other files than the output of wrangler pages functions build (index.js)"),
        ({"_routes.json": FUNCTIONS["_routes.json"]}, "has no _worker.bundle"),
        ({"_worker.bundle": b"not multipart"}, "is not what wrangler pages functions build --outfile writes"),
        ({"_worker.bundle": b"--\r\nx"}, "is not what wrangler pages functions build --outfile writes"),
        ({"_worker.bundle": b"--b\r\nbody without its closing line"}, "is not what wrangler"),
        ({"_worker.bundle": b'--b\r\nname="main"\r\n--b--\r\n'}, "has no metadata part"),
        ({"_worker.bundle": BUNDLE, "_routes.json": b"null"}, "functions/_routes.json is no JSON object"),
        ({"_worker.bundle": BUNDLE, "wrangler.json": b"{}"}, "wrangler configuration (wrangler.json)"),
    ],
)
def test_functions_that_are_no_compiled_bundle_are_refused(
    tmp_path: Path, functions: dict[str, bytes], part: str
) -> None:
    assert part in _refused(tmp_path, BUILD, functions)


def test_functions_with_left_out_entries_are_refused(tmp_path: Path) -> None:
    dir_tar = pack(tmp_path / "dir.tar", BUILD)
    functions_tar = pack(tmp_path / "functions.tar", FUNCTIONS, excluded=["src/"])
    with pytest.raises(files.Refused, match="The directory functions in the work VM holds entries"):
        files.plan(dir_tar, functions_tar)


def test_the_limits_of_cloudflare_pages_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "MAX_ASSET_BYTES", 10)
    assert "has 25 bytes; Cloudflare Pages serves files of at most 25 MiB" in _refused(
        tmp_path, {"static/js/main.1a2b.js": BUILD["static/js/main.1a2b.js"]}
    )
    assert "_worker.bundle has" in _refused(tmp_path, {"index.html": b"x"}, {"_worker.bundle": BUNDLE})
    monkeypatch.setattr(files, "MAX_ASSET_BYTES", 25 * 1024 * 1024)
    monkeypatch.setattr(files, "MAX_ASSETS", 2)
    assert "holds 3 files; Cloudflare Pages deploys at most 2" in _refused(tmp_path, BUILD)
    monkeypatch.setattr(files, "MAX_SPECIAL_BYTES", 5)
    assert "The file _headers has" in _refused(tmp_path, {"index.html": b"x", "_headers": BUILD["_headers"]})


@pytest.mark.parametrize(
    ("path", "extension", "content_type"),
    [
        ("index.html", "html", "text/html"),
        ("a/b.MJS", "MJS", "application/javascript"),
        ("chunks/x.wasm", "wasm", "application/wasm"),
        ("font.woff2", "woff2", "font/woff2"),
        ("data.bin2", "bin2", "application/octet-stream"),
        ("tool/script.py", "py", "text/x-python"),  # not in wrangler's table of web types: Python's own
        (".well-known/security", "", "application/octet-stream"),
        ("a/.htaccess", "", "application/octet-stream"),
        ("trailing.", "", "application/octet-stream"),
        ("README", "", "application/octet-stream"),
    ],
)
def test_extensions_and_content_types_follow_wrangler(path: str, extension: str, content_type: str) -> None:
    assert files.extension(path) == extension
    assert files.content_type(path) == content_type


def test_an_asset_key_is_wranglers_hash_file() -> None:
    """`hashFile` of wrangler for `hello.txt` holding `hello`: blake3("aGVsbG8=" + "txt"), the first 32 hex digits."""
    assert files.asset_key(b"hello", "dir/hello.txt") == blake3.reference(b"aGVsbG8=txt").hex()[:32]
    assert files.asset_key(b"hello", "noext") == blake3.reference(b"aGVsbG8=").hex()[:32]
