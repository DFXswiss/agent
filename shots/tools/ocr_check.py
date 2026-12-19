"""OCR check of screenshots for secrets and personal data.

    python3 ocr_check.py <dir> [<dir>...]

Reads every PNG with tesseract and flags text that looks like a secret or personal data that the invented seed
does not hold: e-mail addresses outside the seed's example domains, long hex or base64 runs, key and token
prefixes, IBANs, phone numbers, private key headers and IP addresses other than localhost.
Prints one line per finding and a summary; exit code 1 if anything was found.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ALLOWED_MAIL = re.compile(r"@(example\.(com|org|net)|dfx\.test|test|invalid|localhost)\b", re.I)
PATTERNS = {
    "mail": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "private-key": re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    "token-prefix": re.compile(r"\b(ghp_|gho_|ghs_|github_pat_|sk-[A-Za-z0-9]{8}|xox[bp]-|AKIA[0-9A-Z]{12}|eyJ[A-Za-z0-9_-]{20})"),
    "long-hex": re.compile(r"\b[0-9a-f]{40,}\b", re.I),
    "long-base64": re.compile(r"\b[A-Za-z0-9+/_-]{48,}={0,2}"),
    "iban": re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}\b"),
    "phone": re.compile(r"\+\d{2}[ \d]{8,}"),
    "ip": re.compile(r"\b(?!127\.0\.0\.1)(?:\d{1,3}\.){3}\d{1,3}\b"),
}


def scan(path: Path) -> list[str]:
    text = subprocess.run(["tesseract", str(path), "-", "--psm", "11"], capture_output=True, text=True).stdout
    found = []
    for kind, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            value = match.group(0)
            if kind == "mail" and ALLOWED_MAIL.search(value):
                continue
            found.append(f"{path.name}\t{kind}\t{value[:80]}")
    return found


def main(dirs: list[str]) -> int:
    paths = sorted(p for d in dirs for p in Path(d).glob("*.png"))
    findings: list[str] = []
    for path in paths:
        findings += scan(path)
    for line in findings:
        print(line)
    print(f"ocr: {len(paths)} images, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
