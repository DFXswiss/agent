from datetime import UTC, datetime
from unittest import TestCase

from scripts.results_check import judge

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
HEAD = "test,last_run,result,ignored_until"
GREEN = "2026-12-25T08:00:00+00:00,passed,"


class ResultsCheckTest(TestCase):
    def test_green_rows_hold_nothing(self) -> None:
        self.assertEqual(judge(f"{HEAD}\nhub/tasks,{GREEN}\n", NOW), (0, ["1 rows, 0 hold the release"]))

    def test_a_red_and_an_old_row_hold(self) -> None:
        text = f"{HEAD}\nhub/tasks,2026-12-25T08:00:00+00:00,failed,\nhub/pulls,2026-12-20T08:00:00+00:00,passed,\n"
        code, lines = judge(text, NOW)
        self.assertEqual((code, lines[0]), (1, "hub/tasks: red"))

    def test_a_list_without_its_head_is_not_judged(self) -> None:
        self.assertEqual(judge("hub/tasks\n", NOW)[0], 2)

    def test_blank_lines_between_the_rows_change_nothing(self) -> None:
        red = "2026-12-25T08:00:00+00:00,failed,"
        for last, code in ((GREEN, 0), (red, 1)):
            rows = [f"hub/tasks,{GREEN}", f"hub/pulls,{GREEN}", f"runner/store,{last}"]
            dense = judge("\n".join([HEAD, *rows]) + "\n", NOW)
            spaced = judge("\n\n".join([HEAD, *rows]) + "\n", NOW)
            self.assertEqual(spaced, dense)
            self.assertEqual(spaced[0], code)
            self.assertEqual(spaced[1][-1], f"3 rows, {code} hold the release")
