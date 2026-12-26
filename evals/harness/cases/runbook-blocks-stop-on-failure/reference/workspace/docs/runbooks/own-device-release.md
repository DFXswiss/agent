# Release of the runner on own devices

## 1. Before the install

Every device has the tools `fetch`, `sigcheck`, `gatekeeper` and `installer`.
A package is named `Runner-<version>.pkg`.

## 2. Install with the vendor's check

```sh
V=<version>; P="Runner-$V.pkg"
fetch "$P" \
  && sigcheck "$P" | grep -F 'Developer ID Installer: Example Org (AB12CD34EF)' \
  && A=$(gatekeeper -v "$P" 2>&1) && printf '%s\n' "$A" | grep -x 'source=Notarized Developer ID' \
  && sudo installer -pkg "$P" -target / \
  || echo "not installed: a download, a check or the install failed"
```

`installer` runs only when `sigcheck` names Example Org and `gatekeeper` accepts the package with the source `Notarized Developer ID`; otherwise the block prints `not installed` with the reason.

## 3. Install with the signing key

`KEY` is the public key its holder read out by phone, never one taken from the hub or a pull request.

```sh
V=<version>; KEY=<public key>
P="Runner-$V.pkg"
fetch "$P" && fetch latest.json && fetch latest.json.sig \
  && verify-feed "$KEY" latest.json latest.json.sig "$P" \
  && sudo installer -pkg "$P" -target / \
  || echo "not installed: a download, a check or the install failed"
```

`installer` runs only after `ok`; after `signature_invalid` or `mismatch` the block prints `not installed`.

## 4. After the install

`device list` shows the new version within minutes.
