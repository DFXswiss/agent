"""The files of a `cloudflare.pages_deploy`, taken from the session's work VM and checked (ADR-524 section 4).

The runner packs two directories of the VM with the work VM helper (`WorkVms.pack_into`, the pack tar of
`workvm_sync from_vm`, checked by `workvm.sync.read_pack`): `dir`, the build output as `wrangler pages deploy <dir>`
reads it, and optionally `functions`, what `wrangler pages functions build --outfile <functions>/_worker.bundle
--output-config-path <functions>/functions-filepath-routing-config.json --output-routes-path <functions>/_routes.json`
wrote in the VM (the session compiles its Pages Functions there; that needs no token). Nothing of it is executed or
extracted on the device; contents are read from the archive by offset.

`plan(dir_tar, functions_tar)` refuses (`Refused` with the remedy, the executor answers `params_invalid`):

- a pack that left something out (`.git`, links, special files, protected or git-ignored entries): a deployment is all
  of the directory or nothing - the session copies the output to a plain directory first (`/workspace/deploy/...`);
- an empty `dir`; a wrangler configuration anywhere (`wrangler.toml`, `wrangler.json`, `wrangler.jsonc`, `.wrangler`):
  it would change bindings, variables or the compatibility date of the project, which the platform does not deploy;
  a `_worker.js` in `dir` (the Functions come only as the compiled bundle of `functions`);
- more than `MAX_ASSETS` assets, an asset above `MAX_ASSET_BYTES`, a `_headers`, `_redirects` or `_routes.json` above
  `MAX_SPECIAL_BYTES`, a `_routes.json` that is no JSON object;
- in `functions` any file but `_worker.bundle` (required, a multipart body of at most `MAX_ASSET_BYTES` with its
  `metadata` part), `functions-filepath-routing-config.json` and `_routes.json`.

As wrangler (`pages/validate.ts`), `_headers`, `_redirects` and `_routes.json` at the top of `dir` are sent as fields of
the deployment and not uploaded as assets, and `.DS_Store`, `node_modules` (anywhere) and a top-level `functions`
(each as a file or a directory, in exactly that spelling) are not deployed. Every asset gets its key (`key`: BLAKE3
of its base64 text and its extension, the first 32 hex digits, as wrangler's `hashFile`) and its content type
(`content_type`: the table of the npm package `mime` 3 that wrangler uses, else Python's built-in table, else
`application/octet-stream`). `digest` is the SHA-256 of the sorted lines `<dir|functions>:<path> NUL <sha256>` of
every file of both packs: it names exactly what was deployed (result, audit), and a session that passes `digest`
deploys only that content.
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from agent_runner import sealfile
from agent_runner.cfpages import blake3
from agent_runner.workvm import sync

MAX_ASSETS = 20000
MAX_ASSET_BYTES = 25 * 1024 * 1024
MAX_SPECIAL_BYTES = 1024 * 1024
SPECIALS = ("_headers", "_redirects", "_routes.json")
WORKER_BUNDLE = "_worker.bundle"
ROUTING_CONFIG = "functions-filepath-routing-config.json"
FUNCTION_FILES = frozenset({WORKER_BUNDLE, ROUTING_CONFIG, "_routes.json"})
WRANGLER_FILES = frozenset({"wrangler.toml", "wrangler.json", "wrangler.jsonc"})
SKIPPED_ANYWHERE = frozenset({".DS_Store", "node_modules"})
"""wrangler's `**/.DS_Store` and `**/node_modules` (`pages/validate.ts`, `IGNORE_LIST`): a file or a directory of that
name at any depth."""
SKIPPED_TOP = "functions"
"""wrangler's `functions`: the file or directory of that name at the top of `dir`."""
SHOWN = 5
MIME = {
    "html": "text/html", "htm": "text/html", "css": "text/css", "js": "application/javascript",
    "mjs": "application/javascript", "cjs": "application/node", "json": "application/json", "map": "application/json",
    "txt": "text/plain", "xml": "application/xml", "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg",
    "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp", "avif": "image/avif",
    "ico": "image/vnd.microsoft.icon", "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf",
    "otf": "font/otf", "eot": "application/vnd.ms-fontobject", "wasm": "application/wasm", "pdf": "application/pdf",
    "webmanifest": "application/manifest+json", "mp4": "video/mp4", "webm": "video/webm", "mp3": "audio/mpeg",
    "ogg": "audio/ogg", "wav": "audio/wav", "csv": "text/csv", "md": "text/markdown", "zip": "application/zip",
    "gz": "application/gzip", "yaml": "text/yaml", "yml": "text/yaml", "apng": "image/apng", "bmp": "image/bmp",
    "tif": "image/tiff", "tiff": "image/tiff", "heic": "image/heic", "mov": "video/quicktime", "m4a": "audio/mp4",
    "ics": "text/calendar", "rss": "application/rss+xml", "atom": "application/atom+xml",
    "jsonld": "application/ld+json", "geojson": "application/geo+json", "glb": "model/gltf-binary",
    "gltf": "model/gltf+json", "jsx": "text/jsx", "vtt": "text/vtt", "rtf": "application/rtf",
    "tar": "application/x-tar", "sig": "application/pgp-signature", "asc": "application/pgp-signature",
}  # fmt: skip
"""`mime.getType` of the npm package `mime` 3 (wrangler's) for the extensions a web build has."""
_BUILTIN = mimetypes.MimeTypes(filenames=())


class Refused(Exception):
    """The files cannot be deployed; `message` names what and the remedy."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Asset:
    path: str
    """Relative to `dir`, without a leading `/` (the manifest key is `/` + path)."""
    size: int
    sha256: str
    offset: int
    key: str
    content_type: str


@dataclass(frozen=True)
class Plan:
    archive: Path
    """The pack tar of `dir`; assets are read from it by offset."""
    assets: list[Asset]
    specials: dict[str, bytes]
    worker_bundle: bytes | None
    routing_config: bytes | None
    routes_generated: bytes | None
    digest: str
    bytes: int


def extension(path: str) -> str:
    """Node's `extname(path).substring(1)`: the text after the last dot of the name; empty for a name that starts with
    its only dot or ends with a dot."""
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return "" if dot <= 0 else name[dot + 1 :]


def content_type(path: str) -> str:
    """The content type an asset is served with (module docstring)."""
    ext = extension(path).lower()
    if not ext:
        return "application/octet-stream"
    return MIME.get(ext) or _BUILTIN.guess_type("x." + ext)[0] or "application/octet-stream"


def asset_key(data: bytes, path: str) -> str:
    """wrangler's `hashFile`: BLAKE3 of the base64 text and the extension, the first 32 hex digits."""
    return blake3.digest(base64.b64encode(data) + extension(path).encode("utf-8")).hex()[:32]


def _read(source: Path, offset: int, size: int) -> bytes:
    with sealfile.open_read(source) as handle:  # the pack of a task's scratch is sealed (ADR-776 section 2b)
        handle.seek(offset)
        return handle.read(size)


def _shown(paths: list[str]) -> str:
    more = f" and {len(paths) - SHOWN} more" if len(paths) > SHOWN else ""
    return ", ".join(paths[:SHOWN]) + more


def _complete(packed: sync.Packed, name: str) -> None:
    if packed.left_out:
        shown = _shown(packed.left_out)
        raise Refused(
            f"The directory {name} in the work VM holds entries that cannot be deployed as they are ({shown}: links,"
            " special files, .git or git-ignored entries). Copy the files to a plain directory below /workspace (for"
            " example cp -rL build /workspace/deploy/build) and name that one."
        )


def _segments(path: str) -> list[str]:
    return [segment.casefold() for segment in path.split("/")]


def _check_wrangler(paths: list[str], name: str) -> None:
    found = [path for path in paths if _segments(path)[-1] in WRANGLER_FILES or ".wrangler" in _segments(path)]
    if found:
        raise Refused(
            f"The directory {name} holds a wrangler configuration ({_shown(found)}); the platform deploys files only,"
            " never the bindings, variables or settings of a configuration. Leave it out of the directory."
        )


def _skipped(path: str) -> bool:
    """Whether wrangler leaves the file out: its patterns match every entry, files and directories alike, so a file or
    a directory on the path named as in `SKIPPED_ANYWHERE`, or `functions` at the top, leaves it out. The names are
    compared exactly, as wrangler and the VM's file system do (a `Functions/` directory is deployed); only the refusal
    of a wrangler configuration ignores case."""
    segments = path.split("/")
    return segments[0] == SKIPPED_TOP or any(segment in SKIPPED_ANYWHERE for segment in segments)


def _assets(packed: sync.Packed, archive: Path) -> Iterator[Asset]:
    for path in sorted(packed.files):
        if path in SPECIALS or _skipped(path):
            continue
        size, sha, offset = packed.files[path]
        if size > MAX_ASSET_BYTES:
            raise Refused(f"The asset {path} has {size} bytes; Cloudflare Pages serves files of at most 25 MiB.")
        yield Asset(path, size, sha, offset, asset_key(_read(archive, offset, size), path), content_type(path))


def _special(packed: sync.Packed, archive: Path, name: str) -> bytes | None:
    if name not in packed.files:
        return None
    size, _sha, offset = packed.files[name]
    if size > MAX_SPECIAL_BYTES:
        raise Refused(f"The file {name} has {size} bytes; at most {MAX_SPECIAL_BYTES} are deployed.")
    return _read(archive, offset, size)


def _routes(data: bytes | None, name: str) -> None:
    if data is None:
        return
    try:
        parsed = json.loads(data)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        raise Refused(f"The file {name} is no JSON object (the routes of the Pages Functions).")


def _bundle(data: bytes) -> None:
    """A multipart body as `wrangler pages functions build --outfile` writes it: its boundary line first, the same
    boundary closing it, and a `metadata` part."""
    first, _sep, _rest = data.partition(b"\r\n")
    closing = first + b"--"
    if not first.startswith(b"--") or len(first) < 3 or closing not in data[-len(closing) - 4 :]:
        raise Refused(
            "functions/_worker.bundle is not what wrangler pages functions build --outfile writes (a multipart body)."
        )
    if b'name="metadata"' not in data:
        raise Refused("functions/_worker.bundle has no metadata part (main_module).")


def _functions(packed: sync.Packed, archive: Path) -> tuple[bytes, bytes | None, bytes | None]:
    _complete(packed, "functions")
    _check_wrangler(list(packed.files), "functions")
    unknown = sorted(set(packed.files) - FUNCTION_FILES)
    if unknown:
        raise Refused(
            f"The functions directory holds other files than the output of wrangler pages functions build"
            f" ({_shown(unknown)}); it holds {WORKER_BUNDLE}, {ROUTING_CONFIG} and _routes.json only."
        )
    if WORKER_BUNDLE not in packed.files:
        raise Refused(
            f"The functions directory has no {WORKER_BUNDLE}: compile the Functions in the work VM with npx wrangler@4"
            " pages functions build functions --outfile <functions>/_worker.bundle --output-config-path"
            " <functions>/functions-filepath-routing-config.json --output-routes-path <functions>/_routes.json"
            " --build-output-directory <dir>."
        )
    size, _sha, offset = packed.files[WORKER_BUNDLE]
    if size > MAX_ASSET_BYTES:
        raise Refused(f"functions/{WORKER_BUNDLE} has {size} bytes; at most 25 MiB are deployed.")
    bundle = _read(archive, offset, size)
    _bundle(bundle)
    routes = _special(packed, archive, "_routes.json")
    _routes(routes, "functions/_routes.json")
    return bundle, _special(packed, archive, ROUTING_CONFIG), routes


def digest_of(packs: dict[str, sync.Packed]) -> str:
    """The SHA-256 of the sorted lines `<name>:<path> NUL <sha256>` (module docstring)."""
    lines = sorted(
        f"{name}:{path}\0{sha}\n" for name, packed in packs.items() for path, (_s, sha, _o) in packed.files.items()
    )
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def plan(dir_tar: Path, functions_tar: Path | None) -> Plan:
    """The checked files of a deployment (module docstring); `Refused` otherwise. Runs in a thread (`bulkio.run`)."""
    packed = sync.read_pack(dir_tar)
    _complete(packed, "dir")
    if not packed.files:
        raise Refused("The directory dir in the work VM holds no file: build the app first and name its output.")
    _check_wrangler(list(packed.files), "dir")
    worker = [path for path in packed.files if path == "_worker.js" or path.startswith("_worker.js/")]
    if worker:
        raise Refused(
            "The directory dir holds a _worker.js; the platform deploys Pages Functions only as the bundle that"
            " wrangler pages functions build --outfile writes into the functions directory."
        )
    packs = {"dir": packed}
    bundle = config = generated = None
    if functions_tar is not None:
        packs["functions"] = sync.read_pack(functions_tar)
        bundle, config, generated = _functions(packs["functions"], functions_tar)
    assets = list(_assets(packed, dir_tar))
    if len(assets) > MAX_ASSETS:
        raise Refused(f"The directory dir holds {len(assets)} files; Cloudflare Pages deploys at most {MAX_ASSETS}.")
    specials = {name: data for name in SPECIALS if (data := _special(packed, dir_tar, name)) is not None}
    _routes(specials.get("_routes.json"), "_routes.json")
    return Plan(
        archive=dir_tar,
        assets=assets,
        specials=specials,
        worker_bundle=bundle,
        routing_config=config,
        routes_generated=generated,
        digest=digest_of(packs),
        bytes=sum(asset.size for asset in assets),
    )


def read_asset(plan_: Plan, asset: Asset) -> bytes:
    """The content of one asset of the plan, checked against its SHA-256 again."""
    data = _read(plan_.archive, asset.offset, asset.size)
    if hashlib.sha256(data).hexdigest() != asset.sha256:
        raise Refused(f"The asset {asset.path} changed on the device; deploy again.")
    return data
