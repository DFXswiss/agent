# The result of a run

- `state`: `passed` or `failed`.
- `exit_code`: the exit code of the command.
- `tail`: the last 2000 characters of its output.
- `files`: only of a run that named result files, also of a red one.
  - `taken`: every file taken, with `path`, `bytes` and `sha256`, sorted by path.
  - `missing`: every named path nothing was taken from, because it is not there, is empty or leads out of the work folder.
  - `reason`: `limit` when the files exceed 200 files or 5,000,000 bytes together; no file is taken then.

## Codes

- `path_invalid`: a named path is absolute, empty or leaves the work folder.
  The run is refused before its command starts (`Refused`).
