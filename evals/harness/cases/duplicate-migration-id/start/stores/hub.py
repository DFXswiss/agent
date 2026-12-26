"""The migrations of the hub's store, in the order they run (by their ID)."""

from stores.series import Migration

SERIES = (
    Migration(
        "20261221120000_subscription_step",
        "CREATE TABLE subscription_step (id text PRIMARY KEY, step text)",
    ),
    Migration(
        "20261224093006_subscription_step_fill",
        "UPDATE subscription_step SET step = 'login' WHERE step IS NULL",
        requires="20261221120000_subscription_step",
    ),
)
