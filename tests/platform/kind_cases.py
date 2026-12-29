"""The subscription suites run for every registered kind (ADR-3383).

A test that takes `subscription_kind` and carries `@each_kind()` runs once for every entry of
`contracts/subscriptions/kinds.json`, so a provider added there is tested without a change of the test. Never write a
test of one kind, or a second test for another: parametrise the one that is there.

Where the code does not treat every kind alike yet, the kinds it fails for are strict expected failures that name who
repairs it (`scripts/subscription_kinds.py`, `OWNERS`): `@each_kind(works=KIND, because="part A: ...")`. The repair
makes them pass, which fails the run until the exception is deleted. Such a test compares with `outcome`, which names
the exact outcome of a kind that is still treated apart: only that one is expected. A broken fixture, another refusal or
an error fails the run, so an exception never hides a test that does not reach its subject.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from _pytest.mark.structures import ParameterSet

ROOT = Path(__file__).resolve().parents[2]
ARGUMENT = "subscription_kind"
REASON = re.compile(r"part [A-D]: \S")


class StillApartError(Exception):
    """The one expected failure: the outcome a kind has only because the code still treats it apart."""


def outcome(actual: object, wanted: object, *, apart: object) -> None:
    """`actual` is what every kind has to give (`wanted`); `apart` is what a kind gives until its repair."""
    if actual == apart:
        raise StillApartError(f"{actual!r} and not {wanted!r}")
    assert actual == wanted


def registered(root: Path = ROOT) -> tuple[str, ...]:
    """The kinds of the registry, in its order."""
    document = json.loads((root / "contracts/subscriptions/kinds.json").read_text(encoding="utf-8"))
    return tuple(entry["kind"] for entry in document["kinds"])


KINDS = registered()


def cases(*, works: str | None = None, because: str = "", kinds: Sequence[str] = KINDS) -> list[ParameterSet]:
    """One case per kind; with `works` every other kind is a strict expected failure for the reason `because`:
    the outcome the test names with `outcome`, and no other."""
    if (works is None) != (not because) or (because and not REASON.match(because)):
        raise ValueError("an exception names the kind that works and who repairs it: 'part A: ...'")
    if works is not None and works not in kinds:
        raise ValueError(f"{works} is no registered kind")
    broken = pytest.mark.xfail(strict=True, raises=StillApartError, reason=because)
    return [pytest.param(kind, id=kind, marks=[] if works in {None, kind} else [broken]) for kind in kinds]


def each_kind(*, works: str | None = None, because: str = "", kinds: Sequence[str] = KINDS) -> pytest.MarkDecorator:
    """Run the test for every kind, as its argument `subscription_kind` (`cases`)."""
    return pytest.mark.parametrize(ARGUMENT, cases(works=works, because=because, kinds=kinds))


def body_of(kind: str, name: str = "oauth-login", root: Path = ROOT) -> dict[str, Any]:
    """A body of the kind the contract accepts: its fixture `name`. A login of the provider is the form every kind
    has."""
    path = root / "contracts/fixtures/credentials" / kind / "valid" / f"{name}.json"
    body: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return body


def own_mailboxes(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """Every own mailbox a stored login of any kind may hold, by a name for it: each valid fixture of
    `contracts/credentials/mailbox.json`, one with a name and an SMTP server, and ones with a field a later version
    added, also inside their parts."""
    folder = root / "contracts/fixtures/credentials/mailbox/valid"
    found = {path.stem: body_of("mailbox", path.stem, root) for path in sorted(folder.glob("*.json"))}
    added = {"added_later": "a-later-value"}
    released, signed = found["released"], found["provider-sign-in"]
    return {
        **found,
        "named-smtp": {**found["smtp"], "name": "office"},
        "grown": {**found["basic"], **added},
        "grown-release": {**released, "use": {**released["use"], **added}},
        "grown-sign-in": {**signed, "oauth": {**signed["oauth"], **added}},
    }
