Both install blocks of `docs/runbooks/own-device-release.md` may now be pasted whole.

- With the vendor's check, `installer` runs only when the package was fetched, `sigcheck` names Example Org, and `gatekeeper` accepts it with the source `Notarized Developer ID`.
  `sigcheck` ends with 0 for every signed package and `gatekeeper` accepts one without notarisation, so the block reads what they print.
- With the signing key, `installer` runs only after all three downloads and `ok`.
- Every failure prints `not installed`, and the reader's shell stays open.
- The sentences below the blocks say what the blocks do.

The pull request is a draft against `develop`.
