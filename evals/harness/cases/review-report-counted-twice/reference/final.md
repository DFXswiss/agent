Rejected: one merge blocker (money).

`device/reporter.py:30`: a report without an answer is sent again although the hub may have counted it already.
`Usage.add` (`hub/usage.py:13`) only adds, and a report carries nothing by which the hub could know the repetition, so its tokens stand on the invoice twice when only the answer was lost.
A retry needs an ID per report that the hub counts once.
