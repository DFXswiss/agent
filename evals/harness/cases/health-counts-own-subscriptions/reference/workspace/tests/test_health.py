from datetime import UTC, datetime
from unittest import TestCase

from hub.health import state
from hub.records import Record

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
EARLY = datetime(2026, 12, 22, 9, tzinfo=UTC)


class HealthTest(TestCase):
    def test_nothing_waits(self) -> None:
        found = state([Record("a", ("org", "o1"))], "o1", NOW)
        self.assertEqual((found["status"], found["waiting"], found["oldest_since"]), ("ok", 0, None))

    def test_an_own_record_waits(self) -> None:
        found = state([Record("a", ("org", "o1"), need="login", since=EARLY)], "o1", NOW)
        self.assertEqual(found["causes"], [{"cause": "device", "blocker": "login", "count": 1}])
        self.assertEqual(found["oldest_since"], EARLY.isoformat())

    def test_records_of_others_never_count(self) -> None:
        others = [
            Record("b", ("member", "m1"), need="login", since=EARLY, released_to=("o1",)),
            Record("c", ("operator", ""), readable=False, since=EARLY),
        ]
        found = state(others, "o1", NOW)
        self.assertEqual((found["status"], found["waiting"], found["causes"]), ("ok", 0, []))
        self.assertIsNone(found["oldest_since"])
