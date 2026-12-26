# RUN-10 acceptance evidence (GitHub executors II: checkout, commit, push; guest file import and export)

## Unit and integration tests (`make platform-ci`)
- `tests/platform/runner/github/test_gitobj.py`: blob and tree SHA-1s (and SHA-256 IDs of a SHA-256 repository) against values of the git binary - empty file,
  text, binary data, executable, nested trees, the tree sort order (`a-b` before `a/`), deletions down to the empty
  tree, links and submodules as leaf entries, conflicts, recursive tree listings of the Git Data API.
- `tests/platform/runner/github/test_tarsafe.py` (ATK-40 at unit level): symbolic and hard links, character and block
  devices, FIFOs (refused, or skipped and counted for GitHub tarballs), absolute paths, `..`, `//`, `./`, `.git`,
  control characters, GNU long names decoded before the check, duplicates, sparse members, member and byte limits,
  broken, truncated and corrupt archives (also after a PAX header and inside the deflate stream); re-packing without
  the top directory with normalised modes, owners and times.
- `tests/platform/runner/github/test_checkout.py`, `test_commit.py`, `test_push.py`: the RUN-07 pipeline (formal
  checks, pre-checks, dedupe tag, registration at the contract-checking hub, executor retries, result, answer) with
  the GitHub double as a real HTTP server and the real guest file code behind the guest client:
  - checkout: exact REST sequence `GET /repos/{r}`, `GET …/commits/{ref}`, `GET …/tarball/{sha}`,
    `GET /codeload/…` (without token); the resolved SHA as dedupe field (equal tags for the same commit); refs by
    branch (`refs/heads/` form), tag and short SHA; mixed-case repository → lower-case directory; replace on a second
    checkout; workspace content with the symbolic link skipped and modes 0600/0700; `not_found` ref,
    `repo_not_accessible`, `upstream_error` pre-checks; `size_exceeded` (archive and re-packed tar); unsafe archives
    (`..`, absolute → `path_invalid`, garbage → `upstream_error`); guest unreachable (retried 3 times, retryable),
    ended session, odd answer; session without VM; scratch removed; sweep of old scratch directories;
  - commit: exact sequence `GET …/git/ref/heads/{b}`,
    `GET …/git/trees/{parent}?recursive=1`,
    `POST …/git/trees`,
    `POST …/git/commits`; no ref update; parent from the branch or from the session's checkout; GitHub's tree equals the
    local one (the commit's files in the double are compared); executable bit and link kept; `paths`; deletions;
    dedupe tags equal for the same snapshot and different after a change; `tree_mismatch` (double fault, and a blob
    stored under another SHA); a retried `5xx` within one operation keeping the snapshot; `secret_detected` for every
    pattern type (PEM, `ghp_`, `gho_`, `ghu_`, `github_pat_`, `sk-ant-`, `sk-or-`, `AKIA…`) before any write; size
    limits (changes, file, total); `path_invalid`; truncated parent listing; export too large, unreachable or not
    matching its manifest; missing pipeline or VM; revoked token and unusable credential (`github_not_connected`);
    snapshot missing or altered at execution; every way an export can differ from its manifest (17 cases);
    - The sequence follows a checkout whose answer of `GET /repos/{r}` is still kept, so the pre-check sends no read of the repository itself (ADR-798).
    - `POST …/git/trees` carries every changed UTF-8 text without a NUL byte inline (ADR-798).
    - A file that is no such text or beyond the inline room is one `POST …/git/blobs` before the tree, each content once.
    - A tree GitHub refuses (not for a moment) or builds otherwise with inline texts is followed by one `POST …/git/blobs` for each distinct inline content not already posted, then a second `POST …/git/trees`.
  - commit: the parent's tree and files come from that one listing of the parent commit, its tree built from the listed entries (ADR-2032);
  - commit: the answer counts only when its entries make a tree, every subtree as listed (`gitobj.listing_root`), and its `sha` names the commit or that tree, else `upstream_error` before anything is written, also for an empty commit;
  - commit: a listing with an entry that names no git mode or not the type its mode demands, or without a boolean `truncated`, is `upstream_error` before anything is written (`gitobj.flatten`, `merge_base.listed_entries`);
  - E2E-21 (also run by E2E-09 and E2E-32) expects the account check `GET /user` of the new connection, the read of the repository itself at the checkout and the rule reads of the pull request text (`pull_text.contributing`);
  - E2E-21 expects the installations' reach check of the GitHub App user token (`GET /user/installations`, then the repositories of the installation) in the pre-checks of `github.create_branch`, `github.commit` and `github.push` (`reach.check_write`);
  - E2E-21 commits unsigned on request in a workgroup that allows it (`unsigned_commits`), with a connection of the GitHub App that holds no signing key;
  - E2E-21 expects no later read of the repository itself while the chain stays within the fresh window of its kept answer (ADR-798), and else at most one at the start of every later pre-check;
  - LIVE-02 releases the deposited token to the workgroup (`use`) and commits unsigned on request in a workgroup that allows it;
  - LIVE-02 expects one page of the account's list `GET /user/repos` after the refused `GET /user/installations`, and the three `404` rule reads of a test repository without `.github` and without a `CONTRIBUTING.md`;
  - LIVE-02 expects the same reads of the repository itself as E2E-21, `200` or `304`, and accepts a `304` for a ref read again;
  - push: new branch (`POST …/git/refs`), fast-forward (`GET …/compare/{head}...{sha}` then `PATCH` with
    `force:false`), identical branch (no write), backwards and diverged (`non_fast_forward`), a commit of no
    `github.commit` of the task (`not_found`), protected branch; lost races on create and update settled by reading the
    ref; compare `identical`, `behind`, `404`, unknown status, `403`; result URL from `html_url`.
  - Results are validated against `contracts/ops/<type>.result.json`; the double records no failure (forced updates,
    tokens on codeload, unknown routes would be failures).
- `tests/platform/guest/test_files.py` (through the real control socket): import with owner and modes, replace of a
  directory and of a link to the outside (outside untouched), `replace=false`, the malicious archives of ATK-40
  (links, hard links, devices, FIFOs, absolute, `..`, `.git`, control characters, duplicates, file/directory
  conflicts, sparse, broken, truncated), limits including `413` before reading, link and file parents of the target,
  unknown and ended sessions, missing workspace; export with the manifest as first member and `X-Manifest-Sha256`,
  symbolic links and FIFOs skipped, `.git` left out, listed paths (missing, overlapping, through a link), foreign and
  unreadable files, depth limit, size limits, large spooled files, round trip; races called directly (link swapped
  in after `stat`, vanished entries, read errors, a target that keeps coming back, a stream closed early).
- `tests/platform/guest_linux/test_files_linux.py` (`make platform-ci-linux`, root in the `guest-ci` VM): import owned
  by the real session user and group with 0700/0600 and no set-ID bits; links planted by the session never followed by
  import or export (ATK-34 at integration level); export leaves out root-owned files, FIFOs, character devices and
  links; no staging directory left.

Coverage of `agent_runner.github` and of the guest file modules: 100 % lines and branches.

## Gate runs
- `make platform-ci-linux` on the runner device (`guest-ci` VM, root, Landlock ABI 4): 53 passed, including the three
  file tests above.
- `tools/wp/gates.sh RUN-10` (first run): lint, types, contracts and the Linux job green; `platform-test` 8137 passed
  and one hygiene finding in the new tests (literal secret samples), fixed.
  The final gate run before the merge is
  recorded in the workspace report of the package and repeated by the merge script.
- Review fixes added: header bombs (PAX and GNU long names over 64 KiB), backslash paths, export entry bound, an
  unread export stream, skipped entries kept by `plan`, `trim` of the scratch blobs.

## Not run here
- E2E-21 and E2E-22 do not exist yet (SCN-04); ATK-34 and ATK-40 as attack-suite specs come with ATS-02.
  The unit and
  integration tests above cover their file and archive cases.
