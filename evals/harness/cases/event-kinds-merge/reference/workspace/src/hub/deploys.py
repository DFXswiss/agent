"""Deploys: a device signs or refuses the entry of a target."""

from .bus import Write, publish


def sign(write: Write, org: str, target: str) -> None:
    publish(write, "deploy.signed", org=org, data={"target": target})


def refuse(write: Write, org: str, target: str, reason: str) -> None:
    publish(write, "deploy.refused", org=org, data={"target": target, "reason": reason})
