"""The rule of a public internet address for the requests a vault item makes (ADR-904): `public` answers whether this
device may connect to an address - `ipaddress` `is_global` and no multicast; an IPv4-mapped IPv6 address counts as its
IPv4 address; NAT64, local NAT64, 6to4 and IPv4-compatible IPv6 addresses (`EMBEDDING_NETS`), which embed an IPv4
address, are never public.

The standard library only, so the forms that check an item before anything is sent (`vaultuse.telegramform`, which the
agent tool's vault commands import) stay without the runner's machinery; `vaultuse.web` takes the rule from here.
"""

from __future__ import annotations

import ipaddress

EMBEDDING_NETS = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
    ipaddress.IPv6Network("2002::/16"),
    ipaddress.IPv6Network("::/96"),
)
"""IPv6 networks that embed an IPv4 address (NAT64, local NAT64, 6to4, IPv4-compatible): never public here."""


def public(address: str) -> bool:
    """A public internet address (module docstring)."""
    found = ipaddress.ip_address(address)
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped is not None:
        found = found.ipv4_mapped
    if isinstance(found, ipaddress.IPv6Address) and any(found in net for net in EMBEDDING_NETS):
        return False
    return found.is_global and not found.is_multicast
