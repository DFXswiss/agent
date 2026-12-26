"""The address of a subscription."""

from .bus import Write, publish


def change(write: Write, org: str, address: str) -> None:
    publish(write, "address.changed", org=org, data={"address": address})
