# The result of a run

- `state`: `passed` or `failed`.
- `exit_code`: the exit code of the command.
- `tail`: the last 2000 characters of its output.

## Codes

- `path_invalid`: a named path is absolute, empty or leaves the work folder.
  The run is refused before its command starts (`Refused`).
