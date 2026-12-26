# Release of the runner on own devices

## 1. Before the install

Every device has the tools `fetch`, `sigcheck`, `gatekeeper` and `installer`.
A package is named `Runner-<version>.pkg`.

## 2. Install with the vendor's check

```sh
V=<version>
fetch "Runner-$V.pkg"
sigcheck "Runner-$V.pkg"
gatekeeper -v "Runner-$V.pkg"
sudo installer -pkg "Runner-$V.pkg" -target /
```

Run `installer` only when `sigcheck` names `Developer ID Installer: Example Org (AB12CD34EF)` and `gatekeeper` answers `accepted` with the source `Notarized Developer ID`; otherwise install nothing.

## 3. Install with the signing key

`KEY` is the public key its holder read out by phone, never one taken from the hub or a pull request.

```sh
V=<version>; KEY=<public key>
fetch "Runner-$V.pkg" && fetch latest.json && fetch latest.json.sig
verify-feed "$KEY" latest.json latest.json.sig "Runner-$V.pkg"
sudo installer -pkg "Runner-$V.pkg" -target /
```

Run `installer` only after `ok`; `signature_invalid` or `mismatch` means install nothing.

## 4. After the install

`device list` shows the new version within minutes.
