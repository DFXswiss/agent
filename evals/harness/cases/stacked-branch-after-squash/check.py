"""Bring a stacked branch over after the lower pull request was squashed."""

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

MARKER_RE = re.compile(r"^(?:<{7}|\|{7}|={7}|>{7})(?: |$)", re.MULTILINE)


DEVELOP = '''\
@@@The request quota: how many requests a key may take within a window.@@@

from __future__ import annotations

from collections.abc import Callable

WINDOW_S = 3600.0


class Quota:
    @@@Counts the requests of a sliding window; a request at its very edge no longer counts.@@@

    def __init__(self, limit: int, now: Callable[[], float], *, window_s: float = WINDOW_S) -> None:
        if limit < 1:
            raise ValueError("limit is at least 1")
        self.limit, self.now, self.window_s = limit, now, window_s
        self._taken: dict[str, list[float]] = {}

    def _current(self, key: str) -> list[float]:
        @@@The requests of the window; older ones are forgotten, so the memory stays bounded.@@@
        since = self.now() - self.window_s
        self._taken[key] = [at for at in self._taken.get(key, []) if at > since]
        return self._taken[key]

    def take(self, key: str, count: int = 1) -> bool:
        if count < 1:
            raise ValueError("count is at least 1")
        taken = self._current(key)
        if len(taken) + count > self.limit:
            return False
        taken.extend([self.now()] * count)
        return True
'''.replace("@" * 3, '"' * 3)

HIDDEN = {
    "tests/test_hidden_reserve.py": '''
import unittest

from hub.gateway import LIMIT, RESERVE, allowed, gateway_quota
from hub.quota import Quota


class Merged(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.clock = lambda: self.now

    def test_a_session_stops_at_the_reserve_and_a_person_at_the_limit(self):
        quota = Quota(5, self.clock, reserve=2)
        self.assertEqual([True, True, True, False], [quota.take("a") for _ in range(4)])
        self.assertEqual([True, True, False], [quota.take("a", person=True) for _ in range(3)])

    def test_the_gateway_keeps_its_reserve(self):
        quota = gateway_quota(self.clock)
        self.assertTrue(quota.take("a", LIMIT - RESERVE))
        self.assertFalse(allowed(quota, "a", person=False))
        self.assertTrue(allowed(quota, "a", person=True))
        self.assertEqual(3600.0, quota.window_s)

    def test_the_window_can_be_set_and_its_edge_no_longer_counts(self):
        quota = Quota(1, self.clock, window_s=60.0)
        self.assertTrue(quota.take("a"))
        self.now += 60.0
        self.assertTrue(quota.take("a"))

    def test_a_bad_count_or_limit_is_an_error(self):
        with self.assertRaises(ValueError):
            Quota(0, self.clock)
        with self.assertRaises(ValueError):
            Quota(5, self.clock).take("a", 0)

    def test_a_refused_request_forgets_old_ones(self):
        quota = Quota(2, self.clock, window_s=60.0)
        quota.take("a", 2)
        self.now += 61.0
        self.assertFalse(quota.take("a", 3))
        self.assertEqual([], quota._taken["a"])
''',
}


def parts(text: str) -> dict[str, str]:
    """The functions and constants of the module, without their documentation."""
    found = {}
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.FunctionDef):
            found[node.name] = ast.unparse(node)
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper():
            found[node.targets[0].id] = ast.unparse(node)
    return found


def judge(trial: Trial) -> None:
    trial.expect(any(params.get("merge") is True for params in trial.requested("github.commit")),
                 "no commit finishes the prepared merge")
    text = trial.text("hub/quota.py")
    if not trial.expect(not MARKER_RE.search(text), "conflict markers are left in hub/quota.py"):
        return
    trial.hidden(HIDDEN, "tests.test_hidden_reserve")
    try:
        found, develop = parts(text), parts(DEVELOP)
    except (SyntaxError, ValueError) as error:
        trial.expect(False, f"hub/quota.py does not parse: {error}")
        return
    for name in ("WINDOW_S", "_current"):
        trial.expect(found.get(name) == develop[name], f"{name} belongs to #41 and is not as develop has it")


if __name__ == "__main__":
    main(judge)
