# ADR-492: One source for the guide for AI agents

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [E-03](../KONZEPT.md#e-03)
- Deviates from DESIGN.md: no
- Summary: `src/agent_platform/guide.md` is the only committed text of the guide for AI agents; the web build writes its bytes as `agents.md`, which the hub keeps serving at `/agents.md`; the committed copies in the documentation and the web client are no longer read by anything and are removed with ordinary git; the protected-name rule of ADR-045 stays as it is

Amends ADR-056 section 8 (where the guide lives) and decision 9 of DBG-01 (the byte copies).

## Context

The guide had three committed copies that a test kept byte-identical: the tool's package data
`src/agent_platform/guide.md`, a copy in the documentation and the web client's `public/` copy that Vite copied into
the build, where the hub serves it as `/agents.md`.
The two copies are files named `agents.md`, which are protected
names (ADR-045): a platform session can neither check them out nor write nor commit them (`github/tarsafe.py`,
`github/commit.py`, `workvm/sync.py`, `agent_guest/policy.py`).
So every platform task that changed the guide left both
copies behind, could not see that (its checkout lacks them; the Python test compared only one of them, the web test
the other) and could not repair it.
On 2026-12-02 pull request #465 did exactly that and left `develop` red; #489
repaired the state with ordinary git.

Consumers of the copies before this change: the web build (`publicDir: 'public'`), the web test
`agents-guide.test.ts`, the Python tests `test_cli.py`, `test_lookup.py`, `test_agent_parity.py` and
`test_install_block.py` (they read the documentation copy), `scripts/guest-ci.sh` (it packed the documentation copy),
and documentation links and paths (`KONZEPT.md`, ADR-056, ADR-095, ADR-110, ADR-320, ADR-351, `11-agent-access.md`).
The hub route reads `agents.md` from the build output (`AGENT_HUB_STATIC_DIR`); the hub image holds only `agent_hub`
and `agent_core` (`test_import_boundaries.py`), so it cannot read the tool's package data at run time.

## Options

1. **Write `agents.md` from the source at web build time (chosen).**
   A small Vite plugin reads
   `src/agent_platform/guide.md` and writes its bytes as `agents.md` into the build output, after Vite's copy of
   `public/` (which since #456 also holds the installable web app) and before the build manifest.
   The hub route, its
   headers and the URL stay unchanged; the build manifest lists the file as before.
   Cost: the web build needs that one
   file next to `web/` (it fails loudly without it, never ships an empty guide).
2. **Serve the guide from the tool's package data at hub start or per request.**
   No build step, but the hub would
   import or ship `agent_platform`, which the hub image boundary forbids, and the build manifest (whose hash the
   security page shows) would no longer describe what the hub serves at `/agents.md`.
3. **Generate the copies by a script before committing.**
   Keeps files named `agents.md` committed, so a platform
   session still cannot run it to the end; the cause stays.
4. **Rename the copies to a non-protected name (for example `docs/platform/<other-name>.md`) and keep a byte test.**
   A session could maintain them, but every guide change would still have to touch three files, and a forgotten copy
   still fails only in CI.
   A copy that nothing needs is not worth a test.
5. **Weaken the protected-name rule for these two paths.**
   Excluded: ADR-045 protects every `agents.md` because
   coding agents load such files as instructions.

Option 1 is the simplest that meets the goal: one committed text, no committed file a session cannot maintain has to
change with the guide, and the served bytes are the source's bytes.

## Decision

1. **One source.**
   `src/agent_platform/guide.md` is the guide.
   The tool ships it as package data
   (`agent-platform guide`), unchanged.
2. **Served from the build.**
   `web/build/guide.ts` (`agentGuide()`, a sequential `writeBundle` hook) writes the exact
   bytes of the source as `agents.md` into the build output.
   Vite still copies `public/` (the web app files), before
   the bundle is written, so the former copy there is overwritten in every build until a person removes it; the build
   manifest's `order: 'post'` hook runs after the plugin and lists the source's bytes.
   The hub serves the file as before at
   `/agents.md` (`text/markdown; charset=utf-8`, `no-cache`), so `https://agent.dfx.swiss/agents.md` stays byte-identical
   to the source.
   `scripts/guest-ci.sh` packs the source together with `web/` for the build comparison.
3. **Documentation points to the source.**
   The documentation links `src/agent_platform/guide.md` and names the URL;
   no document links a former copy.
4. **Drift is impossible to miss.**
   - `tests/platform/test_guide_source.py` (pytest, in every session and in CI): the source is package data; the web
     plugin reads it and writes it into the output, the Vite configuration uses the plugin, and the build check
     compares the output; no file but Markdown prose (code, tests, scripts, configuration of any kind: every file
     that decodes as UTF-8) names a former copy as a path, and no Markdown link targets one.
     It reads the readers,
     never the former copies, so it gives the same answer in a session's checkout (files named `agents.md` absent)
     and on the real tree (still present until removed): a consumer that still needs a former copy fails in both
     instead of passing silently where the file is missing.
   - `npm run build:check` compares `agents.md` of the real build output with the source byte for byte.
     On the real
     tree, where the stale copy in `public/` still exists, this is the proof that it never reaches the output.
     `agents-guide.test.ts` checks the plugin (also over a stale file), its place before the manifest and that
     `public/` holds nothing but the web app files and, until removed, the former copy.
   - The hub test serves the source's bytes unchanged.
5. **The former copies are removed with ordinary git.**
   A platform commit keeps the parent's version of a protected
   file, so this change cannot delete them.
   Nothing reads them any more, so the tree is correct and green while they
   exist; a person removes them afterwards:

   ```sh
   git switch develop && git pull
   git switch -c remove-agent-guide-copies
   git rm docs/platform/agents.md web/public/agents.md
   git commit -S -m "Remove the former copies of the agent guide (ADR-492)."
   git push -u origin remove-agent-guide-copies   # then a pull request into develop
   ```

## Consequences

- A platform session that changes the guide changes one file it can see and commit, and its own test run shows every
  drift.
- Until the person removes them, the two former copies are stale text in the tree that nothing builds, ships or reads.
- The protected-name rule (ADR-045) is unchanged.

## Deviation from DESIGN.md

None.
