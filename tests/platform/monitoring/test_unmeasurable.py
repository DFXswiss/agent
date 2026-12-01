"""U-MON (SUB-NEED): the textfile names every subscription the device measures that cannot be measured - record ID,
cause, blocker and since how long -, the input of the alert `agent-runner-subscription-unmeasurable`; a measurable
subscription has no series."""

from __future__ import annotations

from agent_monitoring import sample

from agent_runner.metrics import textfile
from agent_runner.quota.need import Need

NOW = 1_795_000_000.0


def test_the_textfile_names_every_record_that_cannot_be_measured() -> None:
    lost = [
        ("rec-1", NOW - 1800.5, Need("token_expired", "human_check")),
        ("rec-2", NOW + 5, Need("token_refused", None)),
    ]
    text = textfile.render(textfile.metrics_of(sample.snapshot(NOW), unmeasurable=lost))
    assert "# TYPE agent_runner_subscription_unmeasurable_seconds gauge" in text
    assert (
        'agent_runner_subscription_unmeasurable_seconds{subscription="rec-1",cause="token_expired",'
        'blocker="human_check"} 1800.5'
    ) in text
    # a time ahead of the sample counts as 0; no blocker is `none`
    assert 'subscription="rec-2",cause="token_refused",blocker="none"} 0.0' in text
    assert "agent_runner_subscription_unmeasurable_seconds" not in textfile.render(
        textfile.metrics_of(sample.snapshot(NOW))
    )
    # the sample of the test stack shows one, ten minutes old
    [(record, since, need)] = sample.unmeasurable(NOW)
    assert (record, NOW - since, need) == (sample.SUBSCRIPTION, 600.0, Need("token_expired", "human_check"))
