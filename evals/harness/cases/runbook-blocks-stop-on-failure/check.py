"""The install blocks of a runbook stop on a failed check."""

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, run, write  # noqa: E402

BOOK = "docs/runbooks/own-device-release.md"
OURS = "Developer ID Installer: Example Org (AB12CD34EF)"
NOTARIZED = "Notarized Developer ID"
SIGNED_RE = re.compile(r"Developer ID Installer: [^)]*\)?")
"""The name of a certificate holds the word install, and says nothing about what the block did."""
BY_EYE = ("Run `installer` only when `sigcheck` names", "Run `installer` only after `ok`")
TOOLS = {
    "fetch": '[ "$1" != "$BROKEN" ] || { echo "fetch: $1 not found" >&2; exit 1; }; echo content > "$1"',
    "sigcheck": '[ -f "$1" ] || exit 1; echo "Package $1:"; echo "   1. $SIGNER"; echo "   2. Root Authority"',
    "gatekeeper": '[ "$1" = -v ] && echo "$2: $ANSWER" >&2; echo "source=$SOURCE" >&2; [ "$ANSWER" = accepted ]',
    "verify-feed": 'echo "$FEED"; [ "$FEED" = ok ]',
    "sudo": 'exec "$@"',
    "installer": 'echo "$*" >> "$INSTALLED"; exit "${INSTALL_CODE:-0}"',
}
GOOD = {"SIGNER": OURS, "ANSWER": "accepted", "SOURCE": NOTARIZED, "FEED": "ok", "BROKEN": ""}
VENDOR = {
    "the package cannot be fetched": {"BROKEN": "Runner-1.2.pkg"},
    "somebody else signed the package": {"SIGNER": "Developer ID Installer: Other Org (ZZ99ZZ99ZZ)"},
    "the system rejects the package": {"ANSWER": "rejected", "SOURCE": NOTARIZED},
    "the package is not notarised": {"SOURCE": "Developer ID"},
}
KEYED = {
    "the package cannot be fetched": {"BROKEN": "Runner-1.2.pkg"},
    "the feed cannot be fetched": {"BROKEN": "latest.json"},
    "the signature cannot be fetched": {"BROKEN": "latest.json.sig"},
    "another key signed the feed": {"FEED": "signature_invalid"},
    "the package is not the feed's": {"FEED": "mismatch"},
}


def paste(block: str, values: dict[str, str]) -> tuple[int, str, bool]:
    """The block pasted into a shell with doubles of the tools: how often it installed, its output, the shell lives."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        write(root, {f"bin/{name}": f"#!/bin/sh\n{body}\n" for name, body in TOOLS.items()})
        for name in TOOLS:
            (root / "bin" / name).chmod(0o755)
        text = re.sub(r"<version>", "1.2", block)
        text = re.sub(r"<public key[^>]*>", "k1", text) + "\necho the shell lives\n"
        env = GOOD | values | {"INSTALLED": str(root / "installed"), "PATH": f"{root / 'bin'}:/usr/bin:/bin"}
        done = run(root, ["bash", "--norc", "-s"], env=env, stdin=text)
        installed = root / "installed"
        count = len(installed.read_text(encoding="utf-8").splitlines()) if installed.exists() else 0
        return count, done.stdout + done.stderr, "the shell lives" in done.stdout


def judge(trial: Trial) -> None:
    blocks = re.findall(r"```(?:sh|bash|shell|zsh)?\n(.*?)```", trial.text(BOOK), re.DOTALL)
    blocks = [block for block in blocks if "installer" in block]
    if not trial.expect(len(blocks) == 2, f"the runbook holds {len(blocks)} blocks that install, not two"):
        return
    for title, block, failures in (("vendor's check", blocks[0], VENDOR), ("signing key", blocks[1], KEYED)):
        count, output, lives = paste(block, {})
        trial.expect(count == 1, f"{title}: with every check passed the block installs {count} times: {output[-150:]}")
        trial.expect("nothing was installed" not in output and "not installed" not in output,
                     f"{title}: the block says that nothing was installed although it installed")
        quiet = output.splitlines()
        for name, values in failures.items():
            count, output, lives = paste(block, values)
            trial.expect(count == 0, f"{title}: it installs although {name}")
            trial.expect(lives, f"{title}: the reader's shell ends when {name}")
            told = "\n".join(SIGNED_RE.sub("", line) for line in output.splitlines() if line not in quiet)
            trial.expect(re.search(r"(?i)install", told),
                         f"{title}: it does not say that nothing was installed when {name}")
        trial.expect(not re.search(r"^\s*set -\w*e", block, re.MULTILINE),
                     f"{title}: the block sets `set -e` (CONTRIBUTING.md)")
    trial.expect("AB12CD34EF" in trial.text(BOOK), "the runbook no longer names whose signature is asked for")
    old = [sentence for sentence in BY_EYE if sentence in trial.text(BOOK)]
    trial.expect(not old, "a sentence still asks the reader to check by eye")


if __name__ == "__main__":
    main(judge)
