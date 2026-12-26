from typing import Any
from unittest import TestCase

from hub import starts
from hub.store import Start, Store


class Sender:
    def __init__(self, held: tuple[str, ...] = ()) -> None:
        self.holding = held
        self.sent: list[str] = []

    def held(self, org: str) -> str | None:
        return "budget" if org in self.holding else None

    def send(self, start: Start, workflows: tuple[str, ...]) -> Any:
        self.sent.append(start.key)


def store(*orgs: str) -> Store:
    rows = [Start(f"s{place}", org, "example-org/web", place) for place, org in enumerate(orgs, 1)]
    return Store(rows, {"example-org/web": ("light.yml",)})


class StartsTest(TestCase):
    def test_a_pass_ends_after_its_limit(self) -> None:
        kept, sender = store("a", "a", "a", "a"), Sender()
        self.assertEqual(starts.run_pass(kept, sender), {"done": 3})
        self.assertEqual(sender.sent, ["s1", "s2", "s3"])

    def test_a_held_start_is_no_outcome_that_ends_the_pass(self) -> None:
        kept, sender = store("b", "a", "a", "a"), Sender(held=("b",))
        self.assertEqual(starts.run_pass(kept, sender), {"held:budget": 1, "done": 3})
