"""Deploys: a device signs or refuses the entry of a target."""

from .bus import Write, emit


def sign(write: Write, org: str, target: str) -> None:
    emit(write, "deploy.signed", {"target": target})


def refuse(write: Write, org: str, target: str, reason: str) -> None:
    emit(write, "deploy.refused", {"target": target, "reason": reason})
