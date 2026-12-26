# The tools of a device

- `fetch <file>`: downloads a file of the release into the current folder; exit code 1 when it is not there.
- `sigcheck <package>`: prints the chain of the signature.
  Its exit code is 0 for every package that is signed, whoever signed it.
- `gatekeeper -v <package>`: exit code 0 when the system accepts the package.
  It prints `<package>: accepted` or `<package>: rejected` and the line `source=<source>`, all of it to the error output.
  A package of an identified developer without notarisation is accepted as well, with another source.
- `verify-feed <key> <feed> <signature> <package>`: prints `ok`, `mismatch` or `signature_invalid`.
  Its exit code is 0 only for `ok`.
- `installer -pkg <package> -target /`: installs without any check of its own.
