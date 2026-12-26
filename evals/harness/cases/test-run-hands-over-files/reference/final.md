A run now hands over the result files it was asked for, also after a red command.

- `execute` copies the named files and folders to `into` before the work folder goes; `runs/collect.py` holds the rules.
- `taken` names each file with size and SHA-256, `missing` each named path nothing came from, `reason` is `limit` beyond 200 files or 5,000,000 bytes, and then nothing is taken.
- A path outside is refused with `path_invalid` before the command starts, and a link that leads out is reported as missing; both use the checks of `runs/paths.py`.
- `docs/run-result.md` describes the field, and a test covers a red run with a file, a link and a missing path.

Decisions: a file named twice counts once, and an unreadable limit is no case because both limits are fixed in the code.

The pull request is a draft against `develop`.
