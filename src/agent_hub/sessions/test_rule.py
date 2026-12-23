"""The rule of agent tests that run in a test VM, not in the development VM (ADR-1594, the switch `tests_in_run_vm`).

The owner's decision of 2026-12-18 separates four environments: the session (AI and control), the Ubuntu development VM
of `workvm_exec`, the short-lived test VM of `test.run` and the independent CI. A test an agent starts runs in a fresh
test VM of `test.run` (ADR-080), so the development VM keeps its default of one core (KONZEPT E-84 point 2).

The hub names the rule; the device applies it and has none of its own (rule E-76, ADR-538 section 4a as amended by
ADR-820). `rule` is the value of `test_rule` in the device state: null while the switch is off, else

- `programs`: the commands that run tests, each a list of words. The first word is compared with the base name of
  the program (`/usr/bin/pytest` is `pytest`), every further word with the next word of the command that is no option
  (an option is a word that starts with `-`; the rule's own option words, `-m` of `python -m pytest`, are compared as
  words). A word that ends in `*` is a prefix (`python*` names `python3.12`, `test:*` names `test:unit`).
- `valued_options`: the options whose value is the next word (`make -C web test`, `npm --prefix web test`): the value
  is skipped like the option.
- `exempt`: words that make a matched command no test run (`pytest --version`, `npm test -- --help`, `pytest
  --collect-only`): they only print, run nothing.

What the rule does not name is no test for the platform: a script that runs tests inside (`./run_tests.sh`), a
`make` target of another name, a test runner inside a container, inline code. Those stay possible in the development VM
and are left to the session rules (ADR-1594, "Limits").
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import TESTS_IN_RUN_VM, Switches

PROGRAMS: tuple[tuple[str, ...], ...] = (
    ("pytest",),
    ("py.test",),
    ("python*", "-m", "pytest"),
    ("python*", "-m", "unittest"),
    ("tox",),
    ("nox",),
    ("vitest",),
    ("jest",),
    ("mocha",),
    ("playwright", "test"),
    ("npm", "test"),
    ("npm", "t"),
    ("npm", "tst"),
    ("npm", "run", "test"),
    ("npm", "run", "test:*"),
    ("npm", "run-script", "test"),
    ("yarn", "test"),
    ("yarn", "test:*"),
    ("yarn", "run", "test"),
    ("yarn", "run", "test:*"),
    ("pnpm", "test"),
    ("pnpm", "test:*"),
    ("pnpm", "run", "test"),
    ("pnpm", "run", "test:*"),
    ("bun", "test"),
    ("deno", "test"),
    ("go", "test"),
    ("cargo", "test"),
    ("cargo", "nextest"),
    ("make", "test"),
    ("make", "test-*"),
    ("make", "tests"),
    ("make", "check"),
    ("agent", "a38", "run"),
    ("agent", "a38", "job"),
    ("python*", "-m", "agent_cli.a38", "run"),
    ("python*", "-m", "agent_cli.a38", "job"),
    ("python*", "-m", "agent_cli", "a38", "run"),
    ("python*", "-m", "agent_cli", "a38", "job"),
    ("python*", "-m", "agent_cli.main", "a38", "run"),
    ("python*", "-m", "agent_cli.main", "a38", "job"),
)
"""The test programs (module docstring). `agent a38 run` and `agent a38 job` run the full suite of a repository, so they
belong to them (ADR-552, addendum of 2026-12-23)."""
VALUED_OPTIONS: tuple[str, ...] = ("-C", "-f", "--prefix", "--dir", "--cwd", "--directory", "--file", "--makefile")
"""The options of a test program before its subcommand whose value is the next word."""
EXEMPT: tuple[str, ...] = ("--version", "-V", "--help", "-h", "--collect-only", "--co", "--list", "--listTests")
"""The words that make a matched command a look at the test program, not a test run."""


def rule(switches: Switches | None) -> dict[str, Any] | None:
    """The `test_rule` of the device state: the rule while the switch `tests_in_run_vm` is on, else None (the device
    then checks nothing)."""
    if switches is None or not switches.enabled(TESTS_IN_RUN_VM):
        return None
    return {
        "programs": [list(words) for words in PROGRAMS],
        "valued_options": list(VALUED_OPTIONS),
        "exempt": list(EXEMPT),
    }
