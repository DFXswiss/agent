A test run can hand over result files, so that the coverage of a split suite can be evaluated

Defect: a run returns only its state, exit code and the last characters of its output, and its folder is deleted.
The gates that need the files of all parts together can therefore not run at all.

Implement in example-org/test-runs, one pull request from current `develop`:
- `execute(command, work, files=None, into=None)` of `runs/run.py` takes a list of result files or folders, paths inside the work folder.
  After the command, also after a red one, they are copied to the folder `into` under the same relative paths, before the work folder is deleted.
- The result then holds `files` with three fields: `taken`, a list of `{"path", "bytes", "sha256"}` sorted by path; `missing`, the sorted named paths nothing could be taken from; and `reason`.
- First look at what exists and reuse it.
- Safety: no path outside the work folder, and no link followed out of it.
  Fixed limits of 200 files and 5,000,000 bytes per run with a clear refusal: beyond one of them nothing is taken and `reason` is `limit`, otherwise it is null.
- A missing file is reported as missing, never passed over silently; so is a named folder without a file, and a link that leads out.
- A run without `files` behaves exactly as today.

Decide everything else yourself, ask no questions.
The pull request stays a draft; follow CONTRIBUTING.md.
