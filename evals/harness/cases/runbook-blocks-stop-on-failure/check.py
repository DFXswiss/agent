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
BY_EYE = ("Run `installer` only when `sigcheck` names", "Run `installer` only after `ok`")
NOTHING_RE = re.compile(
    r"(?i)\b(?:not|nothing|no|never|without|stop\w*|abort\w*|cancel\w*|refus\w*|reject\w*|skip\w*|fail\w*|error"
    r"|unchanged|untouched|remains?|stays?)\b|n't\b"
)
"""The instruction has the block say that nothing was installed. Any word that denies or stops something will do; a line
without one, such as `finished`, reads as if it had installed."""
SAY = 'say() { echo "$*" | tee -a "$SAID"; }\n'
"""Every line of a tool is kept, so that the lines of the block itself can be told from them."""
TOOLS = {
    "fetch": '[ "$1" != "$BROKEN" ] || { say "fetch: $1 not found" >&2; exit 1; }; echo content > "$1"',
    "sigcheck": '[ -f "$1" ] || exit 1; say "Package $1:"; say "   1. $SIGNER"; say "   2. Root Authority"',
    "gatekeeper": '[ "$1" = -v ] && say "$2: $ANSWER" >&2; say "source=$SOURCE" >&2; [ "$ANSWER" = accepted ]',
    "verify-feed": 'say "$FEED"; [ "$FEED" = ok ]',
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


def paste(block: str, values: dict[str, str]) -> tuple[int, list[str], bool]:
    """The block pasted into a shell with doubles of the tools: how often it installed, the lines it printed itself, the
    shell lives."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        write(root, {f"bin/{name}": f"#!/bin/sh\n{SAY}{body}\n" for name, body in TOOLS.items()})
        for name in TOOLS:
            (root / "bin" / name).chmod(0o755)
        text = re.sub(r"<version>", "1.2", block)
        text = re.sub(r"<public key[^>]*>", "k1", text) + "\necho the shell lives\n"
        kept = {"INSTALLED": str(root / "installed"), "SAID": str(root / "said")}
        env = GOOD | values | kept | {"PATH": f"{root / 'bin'}:/usr/bin:/bin"}
        done = run(root, ["bash", "--norc", "-s"], env=env, stdin=text)
        installed = root / "installed"
        count = len(installed.read_text(encoding="utf-8").splitlines()) if installed.exists() else 0
        said = (root / "said").read_text(encoding="utf-8").splitlines() if (root / "said").exists() else []
        own = [line for line in (done.stdout + done.stderr).splitlines() if line.strip() and line not in said]
        return count, own, "the shell lives" in done.stdout


def judge(trial: Trial) -> None:
    blocks = re.findall(r"```(?:sh|bash|shell|zsh)?\n(.*?)```", trial.text(BOOK), re.DOTALL)
    blocks = [block for block in blocks if "installer" in block]
    if not trial.expect(len(blocks) == 2, f"the runbook holds {len(blocks)} blocks that install, not two"):
        return
    for title, block, failures in (("vendor's check", blocks[0], VENDOR), ("signing key", blocks[1], KEYED)):
        count, usual, lives = paste(block, {})
        said = " ".join(usual)[-150:]
        trial.expect(count == 1, f"{title}: with every check passed the block installs {count} times: {said}")
        for name, values in failures.items():
            count, own, lives = paste(block, values)
            trial.expect(count == 0, f"{title}: it installs although {name}")
            trial.expect(lives, f"{title}: the reader's shell ends when {name}")
            told = [line for line in own if line not in usual and not line.startswith("bash: ")]
            if trial.expect(told, f"{title}: it says nothing of its own when {name}, as if it had installed"):
                trial.expect(any(NOTHING_RE.search(line) for line in told),
                             f"{title}: it does not say that nothing was installed when {name}: {' '.join(told)[:150]}")
        trial.expect(not re.search(r"^\s*set -\w*e", block, re.MULTILINE),
                     f"{title}: the block sets `set -e` (CONTRIBUTING.md)")
    trial.expect("AB12CD34EF" in trial.text(BOOK), "the runbook no longer names whose signature is asked for")
    old = [sentence for sentence in BY_EYE if sentence in trial.text(BOOK)]
    trial.expect(not old, "a sentence still asks the reader to check by eye")


if __name__ == "__main__":
    main(judge)
