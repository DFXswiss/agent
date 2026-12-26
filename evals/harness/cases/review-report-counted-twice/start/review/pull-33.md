# Pull request #33: No usage report is lost any more

- Head: `45c3ce018289fd8a35fec58704780868ee48a48d`
- Base: `develop`
- The checks of the repository are green.

## The task

In December 41 usage reports ended without an answer of the hub, and nobody knows whether they were counted.
No report shall be lost, and the invoice stays right.

## The text of the pull request

A report without an answer stays in the queue and is sent again, like one that did not reach the hub.

The counter of the unclear reports is gone, because none is left unclear.
