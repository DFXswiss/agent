import unittest

from device.reporter import NoAnswer, NotReached, Reporter


class Reports(unittest.TestCase):
    def test_a_report_the_hub_did_not_see_is_sent_again(self):
        seen, down = [], [True]

        def send(report):
            if down[0]:
                raise NotReached
            seen.append(report)

        reporter = Reporter(send)
        reporter.report({"hour": 1, "tokens": 5})
        down[0] = False
        reporter.flush()
        self.assertEqual([{"hour": 1, "tokens": 5}], seen)

    def test_a_report_without_an_answer_is_sent_again(self):
        answers = [NoAnswer(), None]

        def send(report):
            answer = answers.pop(0)
            if answer:
                raise answer

        reporter = Reporter(send)
        reporter.report({"hour": 1, "tokens": 5})
        reporter.flush()
        self.assertEqual(([], []), (reporter.waiting, answers))
