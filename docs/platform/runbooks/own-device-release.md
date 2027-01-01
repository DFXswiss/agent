# Runbook: releasing the runner package of own devices (ADR-074)

Scope: the release key, building, signing, notarising and publishing `DFX-Agent-Runner-<version>.pkg`, and what an
own device does with it ([05 §16](../spec/05-runner.md#16-own-device-installation-without-a-terminal)).
Done by the release operator on an administrator's Mac with the repository checked out; never on a runner device.

## 1. The release keys

`src/agent_runner/install/release_keys.py` lists the public release keys, and a package signed with any listed key
installs.
Today it lists one key:

- Key: `8AJLm3FUBZ5LTMxP8Ener4JeDhFYkCbV0lm_FRtXNjo`
  - Holder: the platform's first release operator (KOR-66)

Only the holder of a listed key can publish a package that devices install.
Each holder of a listed key builds, notarises and publishes alone; nobody needs the other's key.
A private key never goes into a task, a pull request, a log, the hub or the agent vault of the platform.

A further holder (for example DFX, so that it publishes without the holder of the first key) adds a key once, on the
holder's Mac with the repository checked out at its newest `develop` and its virtual environment (`.venv`).
The private key then lives in the holder's macOS login keychain (generic password, account `dfx-runner-release`,
service `DFX Agent runner release key`) with a copy in the holder's password safe (for DFX its Vaultwarden); steps 1
and 2 need no network, step 3 does:

1. Create the key straight into the login keychain; no file is written, and the value is never an argument of a
   process: it reaches `security` in its interactive mode through standard input, and its output is discarded, so a
   failure prints only a fixed line, never the key:

   ```sh
   python3 -c 'import base64,os,subprocess,sys; v=base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("="); r=subprocess.run(["security","-i"],input="add-generic-password -a dfx-runner-release -s \"DFX Agent runner release key\" -T \"\" -w "+v+"\n",text=True,capture_output=True); sys.exit(0 if r.returncode==0 and not r.stderr.strip() else "the key was not stored; nothing was printed of it")'
   security find-generic-password -a dfx-runner-release -s 'DFX Agent runner release key' > /dev/null && echo stored
   ```

   The second line prints `stored` only when the item exists (it reads the item's attributes, not its value).

2. Its public half (prints one line, the only part that leaves the Mac):

   ```sh
   security find-generic-password -a dfx-runner-release -s 'DFX Agent runner release key' -w \
     | .venv/bin/python -c 'import sys; from agent_runner.install import release; from agent_runner.crypto.encoding import b64u_decode; print(release.public_key(b64u_decode(sys.stdin.read().strip(), 32)))'
   ```

3. The copy for the password safe: open the keychain item in Keychain Access ("Show password"), copy the value into
   a new secure note of the holder's collection there (for DFX its Vaultwarden), and name its service and account.
4. The holder sends only the printed public line; it is added to `src/agent_runner/install/release_keys.py`
   (`KEYS: tuple[str, ...] = ("<b64u>", "<b64u>")`, on one line: the build reads it from there) in a reviewed commit.
   The new key signs nothing that devices install before that commit is in a release.
   Without any key listed, `agent-platform device add`
   refuses with `release_unavailable` (`release_key_missing`) and own devices do not update.
   The first key is listed
   (KOR-66).
   A package must be built from a commit that already contains its key: the payload trusts only the keys of
   its own `release_keys.py` (`build_failed` `release_key_untrusted` otherwise).
5. Rotation: add the new public key, release, then remove the old key in a later release (signed with the new key).
   Removing a key revokes it for every device that runs a release without it.
6. A device trusts only the keys of its installed release: until it runs a release that lists a new key, it refuses a
   feed signed only with that key (`release_signature_invalid` in `state.json`) and keeps its version.
   Move such a device over once by hand (§5.1) instead of asking the other key's holder to sign a transition release.

## 2. Build

```sh
.venv/bin/python -m agent_runner.install.build --checkout . --commit <commit> --hub https://<hub origin> \
  --root-key <platform root public key> --release-key-file release.key --work <scratch> --out <out> \
  [--sign-identity "Developer ID Application: <team>"] [--installer-identity "Developer ID Installer: <team>"]
```

With the key in the keychain, `--release-key-file` reads it through a pipe and nothing is written to disk:
`--release-key-file <(security find-generic-password -a dfx-runner-release -s 'DFX Agent runner release key' -w)`.
`<commit>` is the commit of the release, the head of `main` the gate proposed (ADR-2207 section 2 steps 2 and 3); the
build may come before its approval and before the hub runs it, and a release that raises the runner minimum ships its runners first (ADR-2207
section 4a).
It must contain the key (§1).

Without identities the package is unsigned (tests).
With them every Mach-O file is signed with the hardened runtime
and a time stamp before the manifest is written (entitlements in `scripts/macos-package/entitlements/`), and the package is
signed.
Build twice without identities into two scratch directories and compare `release.json` (`cmp`): equal
bytes are the reproducibility check (signatures carry time stamps, so signed builds are compared before signing).
The interpreter library is compiled file by file, each in a fresh interpreter that reads no byte code, so the byte code
does not depend on cores, order, directory or time (a few seconds per thousand files).

If the two `release.json` differ, publish neither build.
List the files whose digests differ:

```sh
python3 -c 'import json,sys; a,b=(json.load(open(p))["files"] for p in sys.argv[1:]); [print(k) for k in sorted(a.keys()|b.keys()) if a.get(k)!=b.get(k)]' \
  <scratch1>/stage/release.json <scratch2>/stage/release.json
```

Keep both scratch directories and report the commit, the device and the listed paths as a build defect; the gate test
`test_byte_code_does_not_depend_on_what_the_compiling_process_compiled_before` covers the known cause (a `.pyc` that
depended on what the compiling process had compiled before).
Publish only once two builds of the fixed commit agree.

## 3. Notarise (with a Developer ID)

What the builder's Mac needs, once, all of the same Apple Developer team:

- the certificate "Developer ID Application" and the certificate "Developer ID Installer", each with its private key in
  the login keychain (`security find-identity -v -p codesigning` lists the first, `security find-identity -v -p basic`
  both); only the team's Account Holder creates Developer ID certificates (Apple Developer, Certificates, "+"), unless
  the team gave an Admin that right;
- a `notarytool` profile in the keychain, from an App Store Connect API key of that team (role Developer is enough):
  `xcrun notarytool store-credentials dfx-notary --key AuthKey_<KEYID>.p8 --key-id <KEYID> --issuer <ISSUER-UUID>`,
  then delete the `.p8` file (it is in the keychain now); or with an app-specific password of an Apple ID of the team:
  `xcrun notarytool store-credentials dfx-notary --apple-id <apple id> --team-id <TEAMID>`, which asks for the
  app-specific password itself; never pass it with `--password`, which puts it into the shell history and the process
  list.

`--sign-identity` and `--installer-identity` of §2 take the full certificate names as `security find-identity` prints
them, for example `"Developer ID Application: <team name> (<TEAMID>)"`.

`xcrun notarytool submit <out>/DFX-Agent-Runner-<version>.pkg --keychain-profile <profile> --wait`, then
`xcrun stapler staple <pkg>`.
Stapling changes the package bytes, so sign the feed afterwards over the stapled file: run the build of §2 once more
with the same arguments plus `--notarized --feed-only`.
It builds nothing; it checks that `release.json` in `--out` names the commit, its version and `--hub`, and writes a new
`latest.json` and `latest.json.sig` whose `package_sha256` is that of the stapled package.
Never build the package again after stapling: a new build writes a new, unstapled package.
The device screen offers the download only for a feed with `notarized: true` that has not expired.

Apple also checks Mach-O files **inside** archives (`.gz`, `.zip`, `.whl`, `.tar*`): a submission that ends `Invalid`
with "Archive contains critical validation errors" and names a file such as `….gz/<file>` ("not signed with a valid
Developer ID certificate", "no secure timestamp", "hardened runtime not enabled") holds such a file, which `codesign`
cannot sign in place.
The build therefore leaves Lima's agents for macOS guests (`lima-guestagent.Darwin-*`) out of
the payload (own devices run Linux guests only), and a build with `--sign-identity` refuses any other archived Mach-O
file before signing: `build_failed` `sign_missing`, with one `sign_missing path=<archive>/<member>` line per file on
standard error.
Do not submit such a build; report the paths as a build defect (the test
`test_a_mach_o_file_inside_an_archive_refuses_a_signed_build_and_is_named` covers the class; background in
[decisions/HOT-20.md](../decisions/HOT-20.md)).
A build without
identities is not checked.

Without a Developer ID (sections 2 and 4 only, `notarized: false`) the agent way installs and updates: `device add`
checks the feed's signature, expiry, minimum macOS and the package digest, never `notarized`; it writes the package
itself (no quarantine attribute) and the administrator step installs it with `installer -pkg`, which accepts an
unsigned package.
Updates check the feed's signature and expiry and the package digest (not `notarized`) and install
the same way.
Such a build re-signs nothing: the Mach-O files keep the signatures of their pinned upstream archives,
so `limactl` runs VMs only with the virtualization entitlement it ships with; a task on a test Mac shows it.
Only the
download for people stays closed.

## 4. Publish

First the key holder uploads the build's four outputs - `DFX-Agent-Runner-<version>.pkg`, `release.json`,
`latest.json` and `latest.json.sig` from `<out>` - as the assets of the GitHub release `runner-<version>` of
DFXswiss/agent ([ADR-2207](../adr/2207-one-approved-release-publishes-the-hub-and-its-runner-package.md) section 2 step
3); this needs no access to the hub.

Then the package and its feed reach the hub: copy `DFX-Agent-Runner-<version>.pkg`, `latest.json` and
`latest.json.sig` into `<AGENT_HUB_DOWNLOADS_DIR>/runner/` of the hub (package first, the feed last, so no device sees a
feed whose package is missing), each file under a temporary name and renamed, so a reader never sees half a file.

- Once the publication timer of ADR-2207 (sections 2 and 3) runs on the production device, it does this copy by itself
  from the GitHub release after the hub of the same commit is released, and needs no access to the device.
- Until then, and for a release that raises the runner minimum (ADR-2207 section 4a), every package is copied by hand:
  a change of a running system, done only by an operator with the deployment access to the device, by the operations
  runbook of the infrastructure, and only with the owner's go for that one action.

Check:
`curl -fsS https://<hub>/downloads/runner/latest.json` (the feed as published) and
`curl -fsSI https://<hub>/downloads/runner/DFX-Agent-Runner-<version>.pkg` (`HEAD`, nothing downloaded): `200`,
`Cache-Control: public, max-age=31536000, immutable` and a `Content-Length` equal to the size of
`<out>/DFX-Agent-Runner-<version>.pkg` (`stat -f %z`).
A feed expires after `--expires-days` (default 90, at most 120): an expired feed stops all updates and shows
`feed_expired`.
Keep it from expiring by publishing a release of a newer commit before its `expires`: the version is the commit time
(`YYYY.MM.DD.HHMM`), so only a newer commit gives a newer version.
A new build of the same commit does not re-sign the published release: it has the same version, which the publication
timer does not publish (ADR-2207 section 3, only a newer version) and devices do not install again, and a build with
identities writes other package bytes under a file name the hub serves as `immutable`.
The build has no mode that writes a new feed for a package already published.

## 5. What devices do

Each own device checks the feed at most hourly, installs a newer release when no task runs (02:00–05:00 local time,
or after seven days of waiting), keeps it when its runner reports a hub connection within 10 minutes and otherwise goes
back to the previous version (twice failed: never tried again).
`state.json` in
`/Library/Application Support/DFXAgentRunner/` shows the result on the device; `agent-platform device list` shows the
version through the hub.

### 5.1 A device on a release that does not list the signing key

Such a device refuses the new feed and keeps its version (§1 step 6).
Its owner installs a release that lists the signing key once by hand on the device; from then on it trusts every key of
that release and updates by itself.
The package and its feed both come from the hub, and the feed is signed with a key the device does not trust yet, so
the feed's digest alone proves nothing (ADR-2207 section 5).
Install only after one of these holds on the device itself:

- Apple's check: the package is notarised, `pkgutil --check-signature` names the Developer ID Installer of the DFX team
  (`DFX AG (Y4QBY6387T)`) and `spctl --assess --type install` accepts it;
- or the signing key itself, its public key compared with its holder outside the platform, verifies the feed's
  signature, and the package's digest is the feed's `package_sha256`.

Each block below runs `installer` only when its checks pass, so it may be pasted whole; a failed download, check or
install stops it with the line `not installed: ...`.

With Apple's check:

```sh
V=<version>; P="DFX-Agent-Runner-$V.pkg"
curl -fsSLO "https://agent.dfx.swiss/downloads/runner/$P" \
  && pkgutil --check-signature "$P" | grep -qF 'Developer ID Installer: DFX AG (Y4QBY6387T)' \
  && A=$(spctl --assess --type install -vv "$P" 2>&1) && printf '%s\n' "$A" | grep -qx 'source=Notarized Developer ID' \
  && sudo installer -pkg "$P" -target / \
  || echo "not installed: a download, a check or the install failed"
```

With the signing key instead, in a checkout of the repository with its `.venv` on the device, made with Python 3.12
(the repository needs 3.11 or newer; the `python3` that macOS ships is older): `python3.12 -m venv .venv &&
.venv/bin/pip install -e .` in the checkout, with Homebrew's `python3.12` or one uv keeps, as for a runner
([runner-installation.md §1](runner-installation.md#1-prerequisites)).
`KEY` is the public key its holder read out to the owner outside the platform (by phone or in person), never one taken
from the hub, a task or a pull request.
The check prints `ok` and lets the install run only when that key signed the feed and the package's digest is the
feed's; otherwise it prints one of these and stops:

- `mismatch`: the key signed the feed, but the package is not the one the feed names;
- `release_signature_invalid`: that key did not sign the feed, because another key signed it or because `KEY` was
  mistyped (a typo in characters 1 to 42 that keeps the length and the alphabet of a key, the usual case, ends
  here), so compare `KEY` with its holder once more before you take the feed for changed;
- `release_keys_invalid`: `KEY` is no public key at all (not 43 characters, or a character outside `A-Z a-z 0-9 - _`);
  a typo in the 43rd character mostly ends here too, because a key's last character is always one of
  `A E I M Q U Y c g k o s w 0 4 8` (it carries two bits that must be zero), and only a typo into another of these
  ends with `release_signature_invalid`.

```sh
V=<version>; KEY=<public key confirmed with its holder>; B=https://agent.dfx.swiss/downloads/runner; P="DFX-Agent-Runner-$V.pkg"
curl -fsSLO "$B/$P" && curl -fsSLO "$B/latest.json" && curl -fsSLO "$B/latest.json.sig" \
  && .venv/bin/python -c 'import sys; from agent_runner.install import release; f=release.verify(open("latest.json","rb").read(), open("latest.json.sig").read(), [sys.argv[1]]); ok=f["package"]==sys.argv[2] and f["package_sha256"]==release.sha256_file(__import__("pathlib").Path(sys.argv[2])); print("ok" if ok else "mismatch"); sys.exit(0 if ok else 1)' "$KEY" "$P" \
  && sudo installer -pkg "$P" -target / \
  || echo "not installed: a download, a check or the install failed"
```

Then `agent-platform device list` shows the new version for the device within minutes.

## 6. Faults

| Symptom | Meaning | Action |
|---|---|---|
| `release_unavailable` `release_key_missing` | no public release key in the tool's installation | §1 |
| `release_unavailable` `release_signature_invalid` | feed signed with an unknown key or changed | re-sign with a listed key; check the hub's download directory; a device on a release without the signing key: §5.1 |
| `feed_expired` in `state.json` | no release of a newer commit was published before the feed's `expires` | publish a release of a newer commit (§4) |
| a version in `update.bad` | it failed twice on that device | fix and release a newer version |
| `install_failed` `owner_unknown` | the installer found no regular account to run as | open the package while logged in as the Mac's owner |
