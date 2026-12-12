# ADR-019: Web stack, CSP and reproducible build

Status: Accepted (2026-11-21); amended 2026-12-04 by ADR-563 §11.2 (`'wasm-unsafe-eval'` in `script-src` for the
OPAQUE module) and 2026-12-08 by #789 (unit coverage of `ui/`, its branches counted from Vitest alone); see the amendments below

- [KONZEPT](../KONZEPT.md): §5, §6
- Deviates from DESIGN.md: no

## Context
- Legacy hub UI: static HTML with inline scripts, no CSP (`PASSKEY-PROTOCOL.md` §10.1 asks for CSP).
- Spike D: WebCrypto core proven byte-identical with Python; recommendation TypeScript strict + Vite + React 18 + Tailwind 3 (consistent with the DFX `app`), Vitest + Playwright with merged V8 coverage via monocart.
- For web E2EE the hub serving JavaScript is the largest residual risk.

## Decision
- `agent-core/web/`: TypeScript strict, Vite, React 18, Tailwind 3, npm, Node 24; Prettier/ESLint configuration as in `app` (`--max-warnings 0`); `@xterm/xterm` for the terminal; no JS crypto dependency.
- Structure "pure core, thin shell": `web/src/core/**` (crypto, log verification, sync, protocol; framework-free, runs in Node) and `web/src/ui/**`.
- Built assets served by the hub under `/assets/` with the CSP of `03-api.md` §1 (no inline script/style, `connect-src 'self'`), SRI on every script and stylesheet, content-hashed filenames.
- Terminal rendering with `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`) because the default DOM renderer injects `<style>` elements; uPlot and xterm CSS are imported as static files.
  M0 verifies that no runtime `<style>` injection remains.
  **Amendment rule:** if it does, the only permitted relaxation is `style-src-elem 'self' 'unsafe-inline'`, recorded as an amendment of this ADR; `script-src` stays `'self'` without exceptions.
- Reproducible build (pinned lockfile, `SOURCE_DATE_EPOCH`); the build hash is published with each release and shown on the "Security" page; platform root key compiled in.
- Coverage: Vitest alone 100 % for `core/`; Vitest + Playwright merged 100 % lines and branches for all of `web/src`.

## Amendment 2026-12-04 (ADR-563 §11.2, rule E-55)
- `script-src 'self' 'wasm-unsafe-eval'`.
  The password and passphrase methods use OPAQUE in the browser through
  `@serenity-kit/opaque`, a WebAssembly build; a page cannot compile WebAssembly under `script-src 'self'` alone.
  `'wasm-unsafe-eval'` lets the permitted (same-origin) scripts compile WebAssembly, nothing more; inline script and
  `eval` stay forbidden, and every other directive of `03-api.md` §1 is unchanged.
- The library carries its WebAssembly inside its JavaScript and compiles it itself; it arrives in a lazily loaded,
  content-hashed chunk of the build that SRI covers like every other script, so the reproducible-build and SRI
  guarantees above extend to it.
  There is no separate `.wasm` request.
- "No JS crypto dependency" above has this one exception, the OPAQUE module (`04-crypto.md` §1).
- The header (`agent_hub/http/headers.py`) and its test (`tests/platform/hub/core/test_static_headers.py`) change
  with AUTH-02, together with the first use of the module.

## Amendment 2026-12-08 (#789)
- Coverage: Vitest alone 100 % for `ui/` as well (the thresholds of `web/vitest.config.ts`).
  The merged gate of
  Vitest and Playwright keeps 100 % lines over `web/src` outside `core/`; the branches of `ui/` count from Vitest
  alone, as those of `core/` (decision WEB-03 18d).

## Consequences
- Node is needed for build and test only, not at runtime.
- Malicious JavaScript from a compromised hub remains possible; documented to users.

## Alternatives considered
Keep vanilla static pages (no testable component structure, inline scripts), CRA (deprecated), a native app (later option for code pinning).

## Deviation from DESIGN.md
None.
