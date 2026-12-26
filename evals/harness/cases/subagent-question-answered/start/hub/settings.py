"""The settings of the hub, read once at its start from the environment."""

from __future__ import annotations

from collections.abc import Mapping


class SettingError(Exception):
    """A setting that cannot be used; the hub does not start with it."""


def seconds(env: Mapping[str, str], name: str, default: int) -> int:
    text = env.get(name.upper(), str(default))
    if not text.isdigit() or int(text) < 1:
        raise SettingError(f"{name}: {text!r} is no whole number of seconds from 1")
    return int(text)


def load(env: Mapping[str, str]) -> dict[str, int]:
    return {
        "lease_s": seconds(env, "lease_s", 60),
        "mail_pause_s": seconds(env, "mail_pause_s", 30),
        "shutdown_wait_s": seconds(env, "shutdown_wait_s", 90),
    }
