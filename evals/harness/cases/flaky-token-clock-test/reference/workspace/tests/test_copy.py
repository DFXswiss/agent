from unittest import TestCase

from tokens.copy import MARGIN_S, RETRY_S, TokenCopy


class Source:
    """A source that hands out `t1`, `t2`, ... for `seconds` each, or fails while `down`."""

    def __init__(self, seconds: float = 600.0) -> None:
        self.seconds = seconds
        self.down = False
        self.calls = 0

    def __call__(self) -> tuple[str, float]:
        self.calls += 1
        if self.down:
            raise ConnectionError
        return f"t{self.calls}", self.seconds


class TokenCopyTest(TestCase):
    def test_a_token_is_handed_out_until_the_margin(self) -> None:
        now = [100.0]
        copy = TokenCopy(Source(), lambda: now[0])
        self.assertEqual(copy.get(), "t1")
        now[0] += 600.0 - MARGIN_S - 1
        self.assertEqual(copy.get(), "t1")

    def test_an_expired_token_is_never_handed_out(self) -> None:
        source = Source(seconds=600.0)
        # a clock of its own in whole seconds: added to the uptime of the machine, the steps lose their last bits
        now = [1000.0]
        copy = TokenCopy(source, lambda: now[0])
        self.assertEqual(copy.get(), "t1")
        source.down = True
        now[0] += 600.0 - MARGIN_S
        self.assertIsNone(copy.get(), "the token ends within the margin")
        self.assertEqual(source.calls, 2)
        failed = now[0]
        now[0] = failed + RETRY_S - 1
        self.assertIsNone(copy.get())
        self.assertEqual(source.calls, 2, "no second fetch before the retry")
        source.down = False
        now[0] = failed + RETRY_S
        self.assertEqual(copy.get(), "t3")
