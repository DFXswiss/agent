# native/opaque – the repository's own OPAQUE binding

`agent_opaque` is a minimal PyO3/maturin binding of [`opaque-ke`](https://github.com/facebook/opaque-ke) 4, kept in
this repository as ADR-563 section 11.1 and `docs/platform/spec/04-crypto.md` section 1 require (no third-party
Python OPAQUE wrapper).
It exposes exactly the client and server steps of OPAQUE-3DH (RFC 9807) with the cipher suite
of 04-crypto.md section 4.17: OPRF ristretto255-SHA512, 3DH over ristretto255 with SHA-512, and the KSF Argon2id
(version 0x13, 65536 KiB, 3 passes, 4 lanes, 16 zero salt bytes, 64 output bytes).
Its only caller is
`agent_hub.crypto.opaque` (and the runner copy `agent_runner.crypto.opaque`), which holds the profile around it:
identities, handles, wire lengths and error codes.

- File: `src/lib.rs`
  - Content: the binding: `server_setup`, `server_public_key`, `server_registration`, `server_login_start`, `server_login_finish`, `client_registration_start`, `client_registration_finish`, `client_login_start`, `client_login_finish`, `ksf_hash`
- File: `agent_opaque.pyi`
  - Content: the types (mypy reads it through `mypy_path`, so the static gate needs no build)
- File: `Cargo.toml`, `Cargo.lock`
  - Content: every crate pinned by version, the whole tree by checksum
- File: `pyproject.toml`
  - Content: the distribution `agent-opaque` (build backend maturin, pinned)

## Pinning

`opaque-ke`, `argon2`, `sha2`, `rand_core`, `rand_chacha` and `pyo3` are pinned exactly in `Cargo.toml`; `Cargo.lock`
pins every crate of the tree with its checksum, and maturin builds with `locked = true`, so a build never resolves
another version.
The browser twin is `@serenity-kit/opaque` (a WebAssembly build of `opaque-ke` 4), pinned with its
integrity hash in `web/package-lock.json`.
Both run the shared vectors `contracts/vectors/opaque.json`.

## Building

The binding is a distribution of its own; `pip install .` of the repository root (the legacy `Dockerfile`) does not
build it.
It needs a Rust toolchain (1.85 or later) and is installed from this directory, never from a package index:

```sh
make native-opaque              # = python -m pip install ./native/opaque
```

- **Platform tests** (`make platform-test`): run `make native-opaque` in the environment first; the crypto tests of
  the hub and the runner copy import the binding.
- **CI**: every shard of `.github/workflows/platform-runner.yml` builds the wheel itself (cached under the hash of
  this directory, so no job waits for a build job) and installs it.
  `platform-static` needs no build: mypy reads
  `agent_opaque.pyi`.
  The build output (`target/`) is ignored by git.
- **Hub image**: the image build installs the binding from this directory (`pip install ./native/opaque` in a stage
  with the Rust toolchain, or the wheel built that way) before the `hub` extra.
  The hub reaches it only through
  `agent_hub.crypto.opaque`, which no route imports before the password endpoints (AUTH-05).
  `tests/platform/test_import_boundaries.py` keeps the binding out of the `hub` extra, so no index can serve a
  foreign package of that name.
- **Agent tool**: the password method of the tool (AUTH-05) installs it the same way.

## Determinism

Every step takes an optional 32-byte `seed`: ChaCha20 seeded with it replaces the operating system's randomness.
It
exists only for the test vectors (`agent_hub.methods.vectors`); production callers never pass it.
